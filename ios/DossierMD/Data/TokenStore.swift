import CryptoKit
import Foundation
import Security

// Port of data/TokenStore.kt. Storage substitution (ios/PORTING.md):
// - Android DataStore ("mm_session") → iOS: **secrets in the Keychain**
//   (kSecClassGenericPassword, service "com.dossiermd.app",
//   kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly) — the JWT pair, the sealed
//   refresh blobs (biometric + PIN + duress) and the sealed CGM credentials;
//   **non-secret prefs in UserDefaults** (theme, date/time style, sync
//   bookkeeping, CGM status, …). Key strings are kept verbatim from the Kotlin
//   (the private constants carry a `Key` suffix only because Swift, unlike
//   Kotlin, doesn't allow a property and a function to share a name).
// - Kotlin's suspend functions are plain synchronous functions here (Keychain and
//   UserDefaults are synchronous); the *Blocking helpers remain as aliases so the
//   Kotlin call sites port 1:1.

/// Minimal Keychain string store used by TokenStore (and the lock/CGM keys).
enum KeychainStore {
    static let service = "com.dossiermd.app"

    private static func baseQuery(_ account: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
    }

    // TWIN: Android checked DataStore reads. Only item-not-found is absence.
    static func credentialItemRead(status: OSStatus, result: AnyObject?) -> CredentialItemRead {
        if status == errSecItemNotFound { return .absent }
        if status == errSecInteractionNotAllowed { return .deviceLocked }
        guard status == errSecSuccess, let data = result as? Data,
              String(data: data, encoding: .utf8) != nil else { return .unavailable }
        return .present(data)
    }
    static func readCredential(account: String) -> CredentialItemRead {
        var query = baseQuery(account)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        return credentialItemRead(status: status, result: result)
    }
    static func putCredential(value: String, updateStatus: (() -> OSStatus)? = nil, addStatus: (() -> OSStatus)? = nil) -> Bool {
        let account = "native_credentials_v1"
        let attrs: [String: Any] = [kSecValueData as String: Data(value.utf8)]
        let status = updateStatus?() ?? SecItemUpdate(baseQuery(account) as CFDictionary, attrs as CFDictionary)
        if status == errSecSuccess { return true }
        guard status == errSecItemNotFound else { return false }
        var item = baseQuery(account)
        item[kSecValueData as String] = Data(value.utf8)
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return (addStatus?() ?? SecItemAdd(item as CFDictionary, nil)) == errSecSuccess
    }
    static func removeCredential(account: String) -> Bool {
        let status = SecItemDelete(baseQuery(account) as CFDictionary)
        return status == errSecSuccess || status == errSecItemNotFound
    }

    static func get(_ account: String) -> String? {
        data(account).flatMap { String(data: $0, encoding: .utf8) }
    }

    static func data(_ account: String) -> Data? {
        var query = baseQuery(account)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess else { return nil }
        return result as? Data
    }

    static func set(_ value: String?, for account: String) {
        setData(value.map { Data($0.utf8) }, for: account)
    }

    static func setData(_ value: Data?, for account: String) {
        SecItemDelete(baseQuery(account) as CFDictionary)
        guard let value else { return }
        var attrs = baseQuery(account)
        attrs[kSecValueData as String] = value
        attrs[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(attrs as CFDictionary, nil)
    }

    static func remove(_ account: String) {
        SecItemDelete(baseQuery(account) as CFDictionary)
    }

    /// Write `value` in place: update an existing item, add one only when there is none. Unlike
    /// [setData] (delete, then add), a failed write leaves the old value as it was. False when
    /// nothing was written. The statuses are injectable for tests, as in `putCredential`.
    static func putData(_ value: Data, for account: String,
                        updateStatus: (() -> OSStatus)? = nil, addStatus: (() -> OSStatus)? = nil) -> Bool {
        let attrs: [String: Any] = [kSecValueData as String: value]
        let status = updateStatus?() ?? SecItemUpdate(baseQuery(account) as CFDictionary, attrs as CFDictionary)
        if status == errSecSuccess { return true }
        guard status == errSecItemNotFound else { return false }
        var item = baseQuery(account)
        item[kSecValueData as String] = value
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return (addStatus?() ?? SecItemAdd(item as CFDictionary, nil)) == errSecSuccess
    }

    /// Overwrite an EXISTING item in place. [setData] deletes and then adds, so a failed add loses
    /// the old value; this leaves it. False when nothing was replaced (no such item, or an error).
    static func update(_ value: String, for account: String) -> Bool {
        let attrs: [String: Any] = [kSecValueData as String: Data(value.utf8)]
        return SecItemUpdate(baseQuery(account) as CFDictionary, attrs as CFDictionary) == errSecSuccess
    }
}

// TWIN: Android TokenStore.CredentialLoadState/PendingRefresh.
enum CredentialLoadState: Equatable {
    case present(TokenStore.RefreshOwner), refreshOnly(TokenStore.RefreshOwner), locked(String)
    case absent, unavailable
}
struct PendingRefresh: CustomStringConvertible, CustomDebugStringConvertible {
    let request: NativeRefreshRequest
    let owner: TokenStore.RefreshOwner
    var description: String { "PendingRefresh([redacted])" }
    var debugDescription: String { description }
}
enum CredentialItemRead: Equatable, CustomStringConvertible, CustomDebugStringConvertible {
    case present(Data), absent, unavailable, deviceLocked
    var description: String { "CredentialItemRead([redacted])" }
    var debugDescription: String { description }
}

/// One atomic device-only credential journal. Lock mode seals the complete record and keeps
/// its unlocked value and generation-bound sealer in this process. TWIN: Android TokenStore.kt.
final class TokenStore: @unchecked Sendable {
    // TWIN: Android TokenStore.ReminderIdentity. Store-local,
    // non-secret identity; refresh rotation deliberately leaves it unchanged.
    struct ReminderIdentity: Equatable, Sendable { let generation: Int }

    private let reminderDelivery: ReminderDelivery
    private lazy var reminderPublicationValue = ReminderPublication(
        tokens: self, sessionLock: sessionMutationLock, delivery: reminderDelivery
    )
    var reminderPublication: ReminderPublication {
        // Lazy initialization is also serialized; background entry points share this instance.
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        return reminderPublicationValue
    }

    private(set) var coldStartReminderIdentity: ReminderIdentity?

    func reminderIdentity() -> ReminderIdentity? {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard hasSession() else { return nil }
        return ReminderIdentity(generation: sessionGeneration)
    }

    /// Offline unlock may adopt its held UI scope before an access token can be minted.
    /// This identity is for adoption only; capture/publication still require hasSession().
    func reminderAdoptionIdentity() -> ReminderIdentity? {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard refreshToken() != nil else { return nil }
        return ReminderIdentity(generation: sessionGeneration)
    }

    // TWIN: Android TokenStore.RefreshOwner. Compare and publish under the same
    // lock as login/logout/app-lock mutation, never merely check before a save.
    struct RefreshOwner: Sendable, Hashable, CustomStringConvertible, CustomDebugStringConvertible {
        let generation: Int
        let access: String?
        let refresh: String
        var sessionId: String? = nil
        var refreshGeneration: Int64? = nil
        var description: String { "RefreshOwner([redacted])" }
        var debugDescription: String { description }
    }

    /// What one token refresh came to. Every caller that joined the flight gets the same answer.
    enum RefreshResult: Sendable, Equatable {
        /// DossierMD minted a pair and it was published for this owner; the new access token.
        case refreshed(String)
        /// No answer from DossierMD itself: no network, a timeout, a 5xx, or an appliance's
        /// HTML 401/403. The session is untouched.
        case unreachable
        /// A validated temporary refusal, shared without clearing credentials or offline data.
        case deferred(AuthRetry)
        /// DossierMD's JSON refusal; each entry point retains its existing cleanup semantics.
        case refused(RefreshRefusal)
        /// This owner's session is over: DossierMD refused the refresh token (a JSON 401/403,
        /// after which [rejectRefresh] ran), or a sign-out, sign-in or lock replaced the session
        /// before the answer could publish.
        case rejected
        case signInRequired
    }
    private let sessionMutationLock = NSRecursiveLock()
    private var sessionGeneration = 0
    private var loginCount = 0
    private var formatRevision = 0
    private var rejectedGeneration: Int?
    private var rejectedOwnerGeneration: Int?
    final class EndingReservation: @unchecked Sendable {
        let generation: Int
        var notified = false // guarded by sessionMutationLock
        private let lock = NSLock()
        private var valid = true
        init(_ generation: Int) { self.generation = generation }
        var active: Bool { lock.lock(); defer { lock.unlock() }; return valid }
        func retire() { lock.lock(); valid = false; lock.unlock() }
    }
    private var endingReservation: EndingReservation?
    // Synchronous finalization under the owner fence, including headless consumers.
    var onReservedSessionFinalized: () -> Void = {}
    var rejectionCleanupFactory: ((EndingReservation, RefreshRefusal) -> (() -> Bool))?

    func isRejection(for owner: RefreshOwner) -> Bool {
        mutation { rejectedGeneration == sessionGeneration && rejectedOwnerGeneration == owner.generation }
    }

    func reserveReauthentication(_ owner: RefreshOwner) throws -> EndingReservation? {
        try mutation {
            guard requiresRefreshSignIn() else { return nil }
            return try reserveEnding(owner)
        }
    }
    private func reserveEnding(_ owner: RefreshOwner?) throws -> EndingReservation? {
        guard endingReservation == nil else { return nil }
        if let owner {
            guard try readItem(credentialKey) == installedItem,
                  let live = try currentRecord(), owns(owner, live) else { return nil }
        }
        let reservation = EndingReservation(sessionGeneration)
        endingReservation = reservation
        return reservation
    }
    func withEndingReservation(_ reservation: EndingReservation, _ action: () -> Void) -> Bool {
        mutation {
            guard endingReservation === reservation, reservation.active,
                  sessionGeneration == reservation.generation else { return false }
            action()
            return true
        }
    }

    // TWIN: Android releaseEnding. Recover only the UI owner stopped by this reservation.
    func releaseEnding(_ reservation: EndingReservation) {
        let hook = onSessionEndingAborted
        let release = { self.mutation {
            guard self.endingReservation === reservation,
                  self.sessionGeneration == reservation.generation else { return }
            self.endingReservation = nil
            reservation.retire()
            if reservation.notified, let hook { MainActor.assumeIsolated { hook(reservation.generation) } }
        } }
        if hook == nil || Thread.isMainThread { release() }
        else { DispatchQueue.main.sync(execute: release) }
    }
    func finishEnding(_ reservation: EndingReservation, refusal: RefreshRefusal? = nil) -> Bool {
        let finished = withSessionEnding { ending in mutation {
            guard endingReservation === reservation, reservation.active,
                  sessionGeneration == reservation.generation else { return false }
            if refusal == nil { ending() }
            clearValue()
            onReservedSessionFinalized()
            if refusal != nil {
                rejectedGeneration = sessionGeneration
                rejectedOwnerGeneration = reservation.generation
            }
            return true
        } }
        if finished, let refusal { announceRejection(refusal) }
        return finished
    }

    // The app lock's sealers for the unlocked session, both under [sessionMutationLock] and both
    // tied to the generation they were handed over in (see [publishPair]): the
    // key the biometric unlock released, and the PIN the PIN unlock verified. Dropped by
    // [bumpGeneration].
    private var lockKey: (generation: Int, key: SymmetricKey)?
    private var heldPin: (generation: Int, pin: String)?
    // The latest PIN re-seal; each one waits for the one before, so rotations land in order.
    // A password change in flight: the session generation it was sent from, and the
    // first refresh refusal held back while it runs. Both under [sessionMutationLock].
    private var credentialChangeGeneration: Int?
    private var credentialChangeSessionId: String?
    private var deferredRefusal: (owner: RefreshOwner, refusal: RefreshRefusal)?
    // TWIN: Android TokenStore refresh cooldown. Process memory only; never a stored credential.
    private var refreshWait: (generation: Int, fingerprint: SHA256.Digest, retry: AuthRetry)?
    var authRetryNow: @Sendable () -> Double = { Date().timeIntervalSince1970 }

    /// Every change of session goes through here: the generation moves on, so a refresh or re-seal
    /// still in flight for the old session can no longer publish, and the lock's sealers go with
    /// it, since they belong to the session they were handed over in. CryptoKit's SymmetricKey has
    /// no zeroing API: dropping the reference is all that can be done. Call under
    /// [sessionMutationLock]. Twin: Android `TokenStore.bumpGeneration`.
    // TWIN: Android TokenStore.sessionBoundary; web LOCAL_PHI_CLEARED_EVENT.
    static let sessionBoundaryChanged = Notification.Name("dm-token-session-boundary")

    /// Runs [action] on the main thread at every session boundary. The boundary is posted under
    /// [sessionMutationLock], so an observer must never make the poster wait for the main thread
    /// (`addObserver(queue: .main)` does): the main thread may be waiting for that same lock.
    static func onSessionBoundary(_ action: @escaping @MainActor () -> Void) -> NSObjectProtocol {
        onBoundary(sessionBoundaryChanged, action)
    }

    /// [onSessionBoundary] for [formBoundaryChanged]: not at an app lock or its unlock.
    static func onFormBoundary(_ action: @escaping @MainActor () -> Void) -> NSObjectProtocol {
        onBoundary(formBoundaryChanged, action)
    }

    private static func onBoundary(_ name: Notification.Name, _ action: @escaping @MainActor () -> Void) -> NSObjectProtocol {
        NotificationCenter.default.addObserver(forName: name, object: nil, queue: nil) { _ in
            if Thread.isMainThread { MainActor.assumeIsolated { action() } }
            else { DispatchQueue.main.async { action() } }
        }
    }

    /// Every change of session but an app lock and its unlock: what a person typed and a save still on
    /// the wire belong to the login, and wait behind the lock screen. Secrets, one-time codes and
    /// step-up receipts follow [sessionBoundaryChanged] instead. TWIN: Android TokenStore.formEpoch.
    static let formBoundaryChanged = Notification.Name("dm-token-form-boundary")
    private var formRevision = 0

    /// The epoch of typed text, drafts and retry keys: an app lock and the unlock leave it alone.
    func formEpoch() -> Int { mutation { formRevision } }

    /// The login an app lock covers is still open behind it. False for a cold start behind the lock
    /// and for the signed-out look a duress PIN opens. TWIN: Android TokenStore.lockedInPlace.
    var lockedInPlace: Bool { mutation { coversLogin } }
    private var coversLogin = false

    private func bumpGeneration(sameLogin: Bool = false) {
        coversLogin = false
        if !sameLogin { formRevision += 1 }
        endingReservation?.retire()
        endingReservation = nil
        reminderPublication.invalidateIdentity()
        sessionGeneration += 1
        NotificationCenter.default.post(name: Self.sessionBoundaryChanged, object: self)
        if !sameLogin { NotificationCenter.default.post(name: Self.formBoundaryChanged, object: self) }
        credentialChangeGeneration = nil
        credentialChangeSessionId = nil
        deferredRefusal = nil
        heldPin = nil
        lockKey = nil
        refreshWait = nil
        refreshedAccessOwner = nil
    }

    /// Queued notifications cannot reject a subsequent sealed-and-locked login.
    func isCurrentRejection() -> Bool {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        return rejectedGeneration == sessionGeneration
    }

    // Format publication shares the existing session-generation mutation fence.
    // Twins: web AuthProvider sessionEpoch ↔ Android TokenStore displayGeneration.
    func displayGeneration() -> Int {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        return sessionGeneration
    }
    func currentFormatRevision() -> Int {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        return formatRevision
    }
    func reserveFormatRevision(_ generation: Int) -> Int {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard sessionGeneration == generation else { return -1 }
        formatRevision += 1; return formatRevision
    }
    @discardableResult func withDisplayGeneration(_ generation: Int, revision: Int? = nil, _ publish: () -> Void) -> Bool {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard sessionGeneration == generation, revision == nil || revision == formatRevision else { return false }
        publish(); return true
    }

    /// Which login this phone holds: it moves when one ends. Unlike [displayGeneration] it survives an
    /// app lock and new tokens for the same person, so a long health upload still finishes for them.
    func loginGeneration() -> Int { mutation { loginCount } }

    /// Here and not in [onSessionEnding]: an ending that is called off keeps the new phrase, which
    /// may already be the family's only one. Caller holds sessionMutationLock.
    private func loginEnded() {
        loginCount += 1
        FamilyKeyChange.shared.forget()
    }

    /// Runs [publish] only while [expected] is still the login; throws once it has ended.
    func withLogin(_ expected: Int, _ publish: () throws -> Void = {}) throws {
        try mutation {
            guard loginCount == expected else { throw CancellationError() }
            try publish()
        }
    }

    /// A sign-out has begun on this login: what it holds back or deletes must not change any more.
    /// TWIN: Android TokenStore.isEnding.
    var isEnding: Bool { mutation { endingReservation != nil } }

    /// Runs [work] with the session store's lock held. Lock order: this store, then the repository's
    /// publication guard, then the vault. A guarded vault write that asks for the owner takes it first.
    func withSessionLock<T>(_ work: () throws -> T) rethrows -> T { try mutation(work) }

    // TWIN: Android TokenStore.withSessionGeneration. TokenStore → LocalPHI lock order.
    func withSessionGeneration(_ expected:Int,publish:()throws->Void)throws {
        sessionMutationLock.lock();defer{sessionMutationLock.unlock()}
        guard sessionGeneration==expected else{throw CancellationError()}
        try publish()
    }
    func refreshOwner() -> RefreshOwner? {
        mutation { (try? currentRecord()).map { ownerOf($0) } }
    }

    // TWIN: Android beforeSessionAdoptionRead. Test seam for failure at the final storage guard.
    var beforeSessionAdoptionRead: () -> Void = {}

    // TWIN: Android withSessionAdoption. False means stale/superseded; unavailable storage throws
    // so the UI can offer Retry without publishing or retiring the saved owner.
    func withSessionAdoption(_ expected: Int, _ publish: () -> Void) throws -> Bool {
        try mutation {
            guard sessionGeneration == expected else { return false }
            let live: CredentialRecord?
            do {
                beforeSessionAdoptionRead()
                live = try currentRecord()
            } catch is CancellationError { throw CancellationError() }
            catch {
                noteCredentialFailure(error)
                credentialsUnavailable = true
                throw CredentialStorageError()
            }
            guard !credentialsUnavailable else { throw CredentialStorageError() }
            guard let live, !live.refresh_superseded else { return false }
            publish()
            return true
        }
    }

    // TWIN: Android checked owner reads. Refresh-only owners are valid; a read failure is not
    // proof of retirement. Preserve the live record/sealer for the next checked Retry.
    func refreshOwnerChecked() throws -> RefreshOwner? {
        try mutation {
            do {
                let live = try currentRecord()
                guard !credentialsUnavailable else { throw CredentialStorageError() }
                return live.map { ownerOf($0) }
            } catch {
                noteCredentialFailure(error)
                throw error
            }
        }
    }

    func accessForOwner(_ owner: RefreshOwner) -> String? {
        mutation { sessionGeneration == owner.generation ? (try? currentRecord())?.access_token : nil }
    }

    // TWIN: Android accessForOwnerChecked. Absence and unreadability must stay distinct.
    func accessForOwnerChecked(_ owner: RefreshOwner) throws -> String? {
        try mutation {
            guard sessionGeneration == owner.generation else { return nil }
            let live: CredentialRecord?
            do { live = try currentRecord() }
            catch {
                noteCredentialFailure(error)
                throw error
            }
            guard !credentialsUnavailable else { throw CredentialStorageError() }
            return live?.access_token
        }
    }

    /// `changeId` is the password change this refresh asked about: its answer settles that change,
    /// with the session the change issued or with the next pair of the same session.
    func saveRefreshed(_ owner: RefreshOwner, _ tokens: TokenPair, changeId: String? = nil) async throws -> Bool {
        try await publishPair(owner, tokens, replacement: false, changeId: changeId)
    }

    /// End `owner`'s session because DossierMD refused its refresh token, and hand `refusal` (why)
    /// to the rejection cleanup and handler. False, and nothing happens, when `owner` is no longer
    /// the live session.
    ///
    /// Also false while a password change is open for `owner`'s session ([beginCredentialChange]):
    /// the first such refusal is held, and [endCredentialChange] applies it only if the change
    /// published no pair. Once the change commits its `token_version` bump, every request still
    /// carrying the old access token gets a JSON 401 and its refresh is refused `revoked`; ending
    /// the session then wiped the vault and the unsent queue before the change's own answer could
    /// save the new pair. The caller answers unreachable meanwhile.
    @discardableResult func rejectRefresh(_ owner: RefreshOwner, _ refusal: RefreshRefusal = .unknown) -> Bool {
        endRejectedSession(owner, refusal)
    }

    // TWIN: Android endRejectedSession. Direct clear includes absent/locked sessions and uses
    // the same reserved vault cleanup before credentials can be removed.
    private func endRejectedSession(_ owner: RefreshOwner?, _ refusal: RefreshRefusal) -> Bool {
        let reserved: (EndingReservation, () -> Bool)? = withSessionEnding { ending in mutation {
            if let owner, holdRefreshRefusal(owner, refusal) { return nil }
            guard let reservation = try? reserveEnding(owner) else { return nil }
            let cleanup = rejectionCleanupFactory?(reservation, refusal) ?? { self.sessionRejectionCleanup?(refusal); return true }
            reservation.notified = true
            ending()
            return (reservation, cleanup)
        } }
        guard let (reservation, cleanup) = reserved else { return false }
        defer { releaseEnding(reservation) }
        guard cleanup() else { return false } // IO outside the token monitor, before credential removal.
        return finishEnding(reservation, refusal: refusal)
    }

    /// A password change is about to be sent from `owner`'s session: hold back refresh refusals for
    /// it until [endCredentialChange]. Twin: Android `TokenStore.beginCredentialChange`.
    func beginCredentialChange(_ owner: RefreshOwner) {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard sessionGeneration == owner.generation, credentialChangeGeneration == nil else { return }
        credentialChangeGeneration = owner.generation
        credentialChangeSessionId = owner.sessionId
        deferredRefusal = nil
        refreshedAccessOwner = nil
    }

    /// The repository also joins the refresh flight. Hold its old-token refusal during a
    /// credential change just as the authenticated-request path does in rejectRefresh.
    func holdRefreshRefusal(_ owner: RefreshOwner, _ refusal: RefreshRefusal) -> Bool {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard sessionGeneration == owner.generation, refreshToken() == owner.refresh,
              credentialChangeGeneration == owner.generation else { return false }
        refreshedAccessOwner = nil
        if deferredRefusal == nil { deferredRefusal = (owner, refusal) }
        return true
    }

    /// Seal a new change ID into `owner`'s record, under the open fence and before the change is
    /// sent. If the answer is lost, every refresh after the fence closes carries the ID, also after
    /// a restart: the server then hands this device the session the change issued, or rules the
    /// change out. Nil when the login moved on or an earlier change is unsettled; a failed write
    /// throws. Nothing was sent then.
    /// Twin: Android `TokenStore.beginChange`.
    func beginChange(_ owner: RefreshOwner) async throws -> String? {
        guard pendingChange() == nil else { return nil } // its outcome is still unknown
        let id = try requestIdFactory()
        return try await editRecord(owner) { $0.pending_change_id = id } ? id : nil
    }

    /// DossierMD refused the change `id`: nothing was saved, so nothing needs settling.
    func dropChange(_ owner: RefreshOwner, _ id: String) async throws {
        _ = try await editRecord(owner) { if $0.pending_change_id == id { $0.pending_change_id = nil } }
    }

    func pendingChange() -> String? { mutation { (try? currentRecord())?.pending_change_id } }

    /// Put the family keys now in memory behind the app lock too: they are sealed with the login's
    /// record. False when there is no unlocked login. TWIN: Android `resealVaultCustody`.
    func resealVaultCustody() async throws -> Bool {
        guard let owner = refreshOwner() else { return false }
        return try await editRecord(owner) { _ in }
    }

    /// Rewrite the record of `owner`'s login under its seal. A refresh that rotated it meanwhile
    /// only means "read it again", as in ``publishCredentialPair(before:pair:)``.
    private func editRecord(_ owner: RefreshOwner, _ edit: (inout CredentialRecord) -> Void) async throws -> Bool {
        while true {
            guard let live = refreshOwner(), live.generation == owner.generation else { return false }
            guard let s = try snapshot(live, replacement: false) else {
                if refreshOwner() == live { return false }
                continue
            }
            var current = try await Task.detached { try self.decodeSnapshot(s) }.value
            guard matchesCredential(live, current) else { return false }
            edit(&current)
            let next = current
            let stored = try await Task.detached { try self.sealSnapshot(s, next) }.value
            if try commit(s, next, stored, replacement: false) { return true }
        }
    }

    /// The password change sent from `owner`'s session is over. If it `published` its pair the
    /// refusal held meanwhile was for the revoked tokens it replaced, and is dropped, as it is for a
    /// password change with no known outcome (``pendingChange()``); otherwise it
    /// is applied now, through [rejectRefresh], which re-checks that its owner is still the live
    /// session. Twin: Android `TokenStore.endCredentialChange`.
    func endCredentialChange(_ owner: RefreshOwner, published: Bool) {
        sessionMutationLock.lock()
        guard credentialChangeGeneration == owner.generation else { sessionMutationLock.unlock(); return }
        credentialChangeGeneration = nil
        credentialChangeSessionId = nil
        let deferred = deferredRefusal
        deferredRefusal = nil
        sessionMutationLock.unlock()
        if !published, let deferred, pendingChange() == nil { rejectRefresh(deferred.owner, deferred.refusal) }
    }

    /// Publish the pair a password change minted into the session that sent it (`before`, read
    /// before the call). The change bumps `token_version`, which kills every token this phone holds,
    /// so a dropped pair signed the user out at the next 401. Saved without starting a new session
    /// generation, so requests still in flight under the old token retry with this one when they
    /// 401; a refresh that rotated the pair meanwhile (same generation) is overwritten, since its
    /// pair predates the bump and is already dead. A sign-out, lock or other sign-in gets nothing:
    /// saving then would put live tokens behind a lock screen or into someone else's session. With
    /// the lock on, [saveRefreshed] re-seals the new refresh token under the held key or PIN.
    /// Twin: Android `TokenStore.publishCredentialPair`.
    func publishCredentialPair(before: RefreshOwner, pair: TokenPair) async throws -> Bool {
        while true {
            guard let current = refreshOwner(), current.generation == before.generation,
                  mutation({ credentialChangeGeneration == before.generation }) else { return false }
            if try await publishPair(current, pair, replacement: true) { return true }
        }
    }

    // The refresh currently on the wire for each owner — see [refreshSingleFlight].
    // One restore arriving after publication can consume that handoff; a fresh 401 cannot.
    // TWIN: Android data/TokenStore.kt. Guarded by [sessionMutationLock].
    private var refreshedAccessOwner: RefreshOwner?
    let deadlineScheduler: any DeadlineScheduler
    var onRefreshJoined: @Sendable () -> Void = {}
    private struct FlightKey: Hashable, CustomStringConvertible, CustomDebugStringConvertible {
        let generation: Int
        let refresh: String
        var description: String { "FlightKey([redacted])" }
        var debugDescription: String { description }
    }
    private let refreshFlightLock = NSLock()
    private var refreshFlights: [FlightKey: Task<RefreshResult, Never>] = [:]

    /// Run `refresh` for `owner` unless a refresh for that same owner is already running; then
    /// wait for that one instead and share its answer. Twin of Android `TokenStore.refreshOnce`.
    ///
    /// The flights live in the store, not in ApiService: the app runs two ApiService instances
    /// over one TokenStore (the offline-fallback client and the raw one), and a guard per client
    /// sent one refresh POST per client whenever the access token expired. Keyed by the whole
    /// owner, as on Android, so a newer sign-in or unlock never joins an older flight whose answer
    /// could not publish for it anyway.
    ///
    /// `refresh` runs in its own task, so it is not cancelled with the caller that started it: it
    /// finishes and publishes (under [saveRefreshed]'s ownership guard) even after every waiter has
    /// left. A waiter leaves as soon as ITS task is cancelled and gets `CancellationError`, the only
    /// error this throws — a screen deadline must not be held for a POST it no longer wants.
    ///
    /// Not under [sessionMutationLock]: `refresh` is a network call, and every authenticated
    /// request takes that lock ([refreshOwner]).
    func refreshSingleFlight(
        _ owner: RefreshOwner,
        reusePublishedAccess: Bool = false,
        deadline: TimeInterval = OfflinePolicy.readDeadline,
        _ refresh: @escaping @Sendable () async -> RefreshResult
    ) async throws -> RefreshResult {
        let flight = refreshFlight(owner, reusePublishedAccess: reusePublishedAccess, deadline: deadline, refresh)
        onRefreshJoined()
        return try await RefreshWaiter.wait(for: flight)
    }

    /// The flight already running for `owner`, or a new one.
    private func refreshFlight(
        _ owner: RefreshOwner,
        reusePublishedAccess: Bool,
        deadline: TimeInterval,
        _ refresh: @escaping @Sendable () async -> RefreshResult
    ) -> Task<RefreshResult, Never> {
        // Same lock order as session mutation: never hold the flight lock while taking the
        // session lock. Cache publication and owner validation happen before the flight ends.
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        refreshFlightLock.lock(); defer { refreshFlightLock.unlock() }
        if let retry = refreshCooldown(owner, now: authRetryNow()) { return Task { .deferred(retry) } }
        let key = FlightKey(generation: owner.generation, refresh: owner.refresh)
        if let running = refreshFlights[key] { return running }
        guard refreshOwner() == owner else { return Task { self.newerDurableAccess(owner) ?? .rejected } }
        if reusePublishedAccess, !hasPendingRefresh(), !requiresRefreshSignIn(), refreshOwner() == owner, refreshedAccessOwner == owner,
           credentialChangeGeneration != owner.generation, let access = owner.access {
            refreshedAccessOwner = nil
            return Task { .refreshed(access) }
        }
        if refreshOwner() == owner { refreshedAccessOwner = nil }
        let flight = Task.detached {
            let result: RefreshResult
            do {
                result = try await OfflinePolicy.withDeadline(deadline, {
                    // TWIN: Android refreshOnce: persistence, refusal cleanup and cooldown
                    // recording all belong to the worker ceiling, not a foreground waiter.
                    let answer = await refresh()
                    if case .deferred(let retry) = answer { self.recordRefreshRetry(owner, retry) }
                    return answer
                }, scheduler: self.deadlineScheduler) ?? .unreachable
            } catch { result = .unreachable }
            // Before the task completes, so a caller handed this answer never finds the spent
            // flight again: the next 401 after a failed refresh must POST anew.
            self.endRefreshFlight(key)
            return result
        }
        refreshFlights[key] = flight
        return flight
    }

    func refreshCooldown(_ owner: RefreshOwner, now: Double? = nil) -> AuthRetry? {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard sessionGeneration == owner.generation, refreshToken() == owner.refresh,
              let wait = refreshWait, wait.generation == owner.generation,
              wait.fingerprint == SHA256.hash(data: Data(owner.refresh.utf8)) else { return nil }
        guard wait.retry.deadlineEpochSeconds > (now ?? authRetryNow()) else {
            refreshWait = nil
            return nil
        }
        return wait.retry
    }

    private func recordRefreshRetry(_ owner: RefreshOwner, _ retry: AuthRetry) {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        guard sessionGeneration == owner.generation, refreshToken() == owner.refresh else { return }
        refreshedAccessOwner = nil
        refreshWait = (owner.generation, SHA256.hash(data: Data(owner.refresh.utf8)), retry)
    }

    private func endRefreshFlight(_ key: FlightKey) {
        refreshFlightLock.lock(); defer { refreshFlightLock.unlock() }
        refreshFlights[key] = nil
    }

    // Keychain accounts (secrets / sealed blobs).
    private let accessKey = "access"
    private let refreshKey = "refresh"
    // Biometric app-lock: sealed refresh token (iv:ciphertext).
    private let encRefreshKey = "enc_refresh"
    // PIN app-lock with duress (see [PinLock]). `enc_refresh_pin` is the real refresh sealed
    // under the real-PIN key; `duress_seal` is ALWAYS present (a filler when no duress PIN is
    // set) so the at-rest artifact set never reveals whether duress is armed.
    private let encRefreshPinKey = "enc_refresh_pin"
    private let duressSealKey = "duress_seal"
    // On-device LibreView (CGM): the sealed credentials are the ONE sensitive CGM value.
    private let cgmCredsKey = "cgm_creds"

    // UserDefaults keys (non-secret prefs + bookkeeping) — key strings verbatim from the Kotlin.
    private let bioEnabledKey = "biometric_enabled"
    private let pinEnabledKey = "pin_enabled"
    // Auto-lock idle timeout in minutes (0 = lock immediately on return to foreground).
    private let lockTimeoutKey = "lock_timeout_min"
    // Whether we've already offered to set up biometric unlock (so we ask once, not every login).
    private let bioPromptShownKey = "biometric_prompt_shown"
    private let sourceIdKey = "health_source_id"
    // "_v2": the v1 cursor advanced even on empty syncs, pinning the window to "now"
    // and hiding backfilled history. Bumping the key resets that stale cursor once.
    private let lastSyncKey = "last_sync_v2"
    private let healthCatchUpKey = "health_catch_up"
    private let healthGrantedKey = "health_access_granted"
    private let themeKey = "theme_mode"
    private let accentKey = "accent"
    private let highContrastKey = "high_contrast"
    private let widgetSnapshotKey = "widget_snapshot"
    private let dateStyleKey = "date_style"
    private let timeStyleKey = "time_style"
    private let shownNotesKey = "shown_notification_ids"
    private let scheduledDosesKey = "scheduled_doses"
    // User ids that have dismissed/finished the getting-started wizard. Keyed by
    // user so the flag doesn't leak between accounts on a shared device.
    private let gettingStartedDoneKey = "getting_started_dismissed"
    // Non-sensitive CGM sync bookkeeping (which person, resolved region, dedup watermark, status).
    private let cgmConnectedKey = "cgm_connected"
    private let cgmRegionKey = "cgm_region"
    private let cgmMemberKey = "cgm_member"
    // The LibreLinkUp patient this connection imports (see LibreLinkUpClient `selectPatient`).
    private let cgmPatientKey = "cgm_patient"
    private let cgmSourceIdKey = "cgm_source_id"
    private let cgmWatermarkKey = "cgm_watermark"
    private let cgmLastSyncKey = "cgm_last_sync"
    private let cgmLastErrorKey = "cgm_last_error"
    private let cgmReadingCountKey = "cgm_reading_count"
    // Data & background settings (see Data/BackgroundPolicy.swift) — how much battery and mobile
    // data this device may spend in the background. Device data policy, not session state: they
    // describe THIS phone's connection, not the account. Both the KEY strings and the VALUE shapes
    // ("true"/"false") are platform-identical with the Android twin — deliberately not this store's
    // older "1"/"0" convention — so a setting written on one platform reads identically on the
    // other. Deliberately EXCLUDED from [clear] below (the same tier as GlucoseObserver's
    // `healthkit_glucose_observer_enabled`): logging out must not reset how this device may use
    // data. There is no `bg_level` key on iOS — the Android "Background activity" cadence has no
    // counterpart here (see Data/BackgroundPolicy.swift).
    private let bgWifiOnlyKey = "bg_wifi_only"
    private let bgJobHealthKey = "bg_job_health"

    private let defaults = UserDefaults.standard
    private let sessionRejectionLock = NSLock()
    private var sessionRejectionCleanup: (@Sendable (RefreshRefusal) -> Void)?
    private var sessionRejectionHandler: (@Sendable (RefreshRefusal) -> Void)?
    // TWIN: Android data/TokenStore.kt onSessionEnding. Synchronous Main hook BEFORE token/PHI
    // clearing or repository cleanup. It only clears UI state/cancels jobs; never schedules a Task.
    private var sessionEndingHook: (@MainActor @Sendable () -> Void)?
    private var sessionEndingAbortedHook: (@MainActor @Sendable (Int) -> Void)?
    var onSessionEndingAborted: (@MainActor @Sendable (Int) -> Void)? {
        get { sessionRejectionLock.lock(); defer { sessionRejectionLock.unlock() }; return sessionEndingAbortedHook }
        set { sessionRejectionLock.lock(); defer { sessionRejectionLock.unlock() }; sessionEndingAbortedHook = newValue }
    }
    var onSessionEnding: (@MainActor @Sendable () -> Void)? {
        get {
            sessionRejectionLock.lock(); defer { sessionRejectionLock.unlock() }
            return sessionEndingHook
        }
        set {
            sessionRejectionLock.lock(); defer { sessionRejectionLock.unlock() }
            sessionEndingHook = newValue
        }
    }

    // Enter Main BEFORE taking sessionMutationLock: a worker waiting for Main under that lock
    // would deadlock Main's owner reads. Ownership/deferral checks and the hook stay atomic.
    private func withSessionEnding<T>(_ operation: (() -> Void) -> T) -> T {
        guard let hook = onSessionEnding else { return operation({}) }
        if Thread.isMainThread { return operation { MainActor.assumeIsolated { hook() } } }
        return DispatchQueue.main.sync { operation { MainActor.assumeIsolated { hook() } } }
    }

    func notifySessionEnding() { withSessionEnding { ending in ending() } }

    private func pref(_ key: String) -> String? { defaults.string(forKey: key) }
    private func setPref(_ key: String, _ value: String?) {
        if let value { defaults.set(value, forKey: key) } else { defaults.removeObject(forKey: key) }
    }

    private func isNullOrBlank(_ s: String?) -> Bool {
        (s ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Cached copy of `biometric_enabled` so the hot synchronous token-read path
    /// needn't hit storage. Set by [loadFlags] at startup and by enable/disable.
    private(set) var biometricMode: Bool = false
    /// Same for the PIN lock. Either lock ⇒ [lockMode] ⇒ tokens live only in `record`
    /// (no plaintext at rest) until an unlock repopulates them.
    private(set) var pinMode: Bool = false

    /// True when EITHER on-device lock (biometric or PIN) is armed — the "keep plaintext in
    /// memory only" mode used by the hot token-read path.
    var lockMode: Bool { biometricMode || pinMode }

    func setSessionRejectionCleanup(_ cleanup: (@Sendable (RefreshRefusal) -> Void)?) {
        sessionRejectionLock.lock()
        sessionRejectionCleanup = cleanup
        sessionRejectionLock.unlock()
    }

    func setSessionRejectionHandler(_ handler: (@Sendable (RefreshRefusal) -> Void)?) {
        sessionRejectionLock.lock()
        sessionRejectionHandler = handler
        sessionRejectionLock.unlock()
    }

    // TWIN: Android TokenStore.kt. One device-only item carries journal and credentials.
    private let credentialKey = "native_credentials_v1"
    private let beforeCredentialWrite: () throws -> Void
    private let afterCredentialWrite: () throws -> Void
    private let requestIdFactory: () throws -> String
    private let apiBase: () -> String
    private let credentialReader: (String) -> CredentialItemRead
    private let pinResealer: (String, String, String) throws -> String?
    private let biometricResealer: (SymmetricKey, String, String) throws -> String?
    private let credentialKeyAvailable: () throws -> Bool
    private let credentialRemover: (String) -> Bool
    var beforeCredentialRead: () throws -> Void = {}
    private var record: CredentialRecord?
    private var installedItem: String?
    private var credentialsLoaded = false
    private var credentialsUnavailable = false
    private var credentialDeviceLocked = false
    // A session that ended while its stored credential could not be removed: that credential's
    // fingerprint, or ``anyCredential`` when it could not be read. Every read of the store tries the
    // removal again first (``readItem(_:)``), so it is never opened again, and a session stored since
    // is left alone. Kept outside the Keychain, which is what failed, so that it outlives the process.
    // TWIN: Android `condemned`.
    private var condemned: String? {
        get { defaults.string(forKey: "session_removal_pending") }
        set { defaults.set(newValue, forKey: "session_removal_pending") }
    }
    private static let anyCredential = "any"

    // TWIN: Android credentialFailureMessage. Keep both copy lines byte-identical.
    func credentialFailureMessage() -> String {
        mutation { credentialDeviceLocked ? "Unlock your device and try again." : "Couldn't read your saved sign-in. Try again." }
    }

    private func noteCredentialFailure(_ error: Error) {
        let status = error as NSError
        credentialDeviceLocked = status.domain == NSOSStatusErrorDomain && status.code == Int(errSecInteractionNotAllowed)
    }

    init(beforeCredentialWrite: @escaping () throws -> Void = {},
         afterCredentialWrite: @escaping () throws -> Void = {},
         requestIdFactory: @escaping () throws -> String = newRefreshRequestId,
         apiBase: @escaping () -> String = { Network.baseURL.absoluteString },
         deadlineScheduler: any DeadlineScheduler = SystemDeadlineScheduler.shared,
         credentialReader: @escaping (String) -> CredentialItemRead = KeychainStore.readCredential,
         credentialRemover: @escaping (String) -> Bool = KeychainStore.removeCredential,
         credentialKeyAvailable: @escaping () throws -> Bool = AppLock.keyExistsChecked,
         pinResealer: @escaping (String, String, String) throws -> String? = { pin, current, plaintext in
             guard PinLock.open(pin, current) != nil else { return nil }
             return PinLock.seal(pin, Data(plaintext.utf8))
         },
         biometricResealer: @escaping (SymmetricKey, String, String) throws -> String? = { key, current, plaintext in
             _ = try AppLock.open(key: key, current)
             return try AppLock.reseal(key, Data(plaintext.utf8))
         },
         reminderDelivery: ReminderDelivery = .system) {
        self.beforeCredentialWrite = beforeCredentialWrite
        self.afterCredentialWrite = afterCredentialWrite
        self.requestIdFactory = requestIdFactory
        self.apiBase = apiBase
        self.deadlineScheduler = deadlineScheduler
        self.credentialReader = credentialReader
        self.credentialRemover = credentialRemover
        self.credentialKeyAvailable = credentialKeyAvailable
        self.pinResealer = pinResealer
        self.biometricResealer = biometricResealer
        self.reminderDelivery = reminderDelivery
        // Snapshot the checked journal before publication is reachable. Later saves cannot
        // masquerade as the initial restored session of a headless launch.
        loadFlags()
        coldStartReminderIdentity = reminderIdentity()
    }

    private func mutation<T>(_ body: () throws -> T) rethrows -> T {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        return try body()
    }

    private func readItem(_ account: String) throws -> String? {
        do {
            try beforeCredentialRead()
            try finishRemoval()
            switch credentialReader(account) {
            case let .present(data):
                guard let value = String(data: data, encoding: .utf8) else { throw CredentialStorageError() }
                return value
            case .absent: return nil
            case .unavailable: throw CredentialStorageError()
            case .deviceLocked: throw NSError(domain: NSOSStatusErrorDomain, code: Int(errSecInteractionNotAllowed))
            }
        } catch {
            noteCredentialFailure(error)
            throw error
        }
    }

    private var legacyAccounts: [String] { [accessKey, refreshKey, encRefreshKey, encRefreshPinKey, duressSealKey] }
    private func cleanupLegacy() throws {
        for account in legacyAccounts {
            guard credentialRemover(account) else { throw CredentialStorageError() }
        }
        setPref(bioEnabledKey, nil); setPref(pinEnabledKey, nil)
    }

    // TWIN: Android legacyCredentials. The same precedence drives migration and widgets.
    private func legacyCredentials() throws -> StoredCredentials? {
        var legacy: [String: String] = [:]
        for account in legacyAccounts { legacy[account] = try readItem(account) }
        let plaintext = legacy[accessKey] != nil || legacy[refreshKey] != nil
        let lockEvidence = [encRefreshKey, encRefreshPinKey, duressSealKey].contains { legacy[$0] != nil }
            || pref(pinEnabledKey) != nil || pref(bioEnabledKey) != nil
        if plaintext && lockEvidence { throw CredentialStorageError() }
        if pref(pinEnabledKey) == "true" {
            guard let payload = legacy[encRefreshPinKey], let duress = legacy[duressSealKey] else { throw CredentialStorageError() }
            return StoredCredentials(mode: "pin", payload: payload, duress_seal: duress)
        }
        if pref(bioEnabledKey) == "true" {
            guard let payload = legacy[encRefreshKey] else { throw CredentialStorageError() }
            return StoredCredentials(mode: "biometric", payload: payload)
        }
        if [encRefreshKey, encRefreshPinKey, duressSealKey].contains(where: { legacy[$0] != nil }) { throw CredentialStorageError() }
        if let refresh = legacy[refreshKey] {
            var value = try CredentialRecord.decodeUnlocked(refresh, apiBase: apiBase())
            value.access_token = legacy[accessKey]
            return StoredCredentials(mode: "none", payload: try value.encode(includeAccess: true))
        }
        if legacy[accessKey] != nil { throw CredentialStorageError() }
        return nil
    }

    // Update in place; checked verify and cleanup precede any acknowledgement or POST.
    private func writeCredentials(_ stored: StoredCredentials, durableTransition: () -> Void = {}) throws -> String {
        do {
            let raw = try stored.encode()
            try beforeCredentialWrite()
            guard KeychainStore.putCredential(value: raw) else { throw CredentialStorageError() }
            durableTransition()
            guard try readItem(credentialKey) == raw else { throw CredentialStorageError() }
            try afterCredentialWrite()
            try cleanupLegacy()
            return raw
        } catch { throw CredentialStorageError() }
    }

    @discardableResult func loadFlags() -> CredentialLoadState { loadCredentials() }

    // TWIN: Android credentialState. Rereading a sealed container must not retire a live unlock.
    func credentialState() -> CredentialLoadState {
        mutation {
            if endingReservation != nil { return .unavailable }
            do {
                let raw = try readItem(credentialKey)
                if credentialsUnavailable {
                    guard let live = record else { return loadCredentials() }
                    // A Retry may revalidate this unlock, never import another durable owner.
                    guard let raw, raw == installedItem else { throw CredentialStorageError() }
                    let stored = try StoredCredentials.decode(raw)
                    if stored.mode == "biometric" {
                        guard try credentialKeyAvailable() else { throw CredentialStorageError() }
                    }
                    try cleanupLegacy()
                    credentialsUnavailable = false
                    credentialDeviceLocked = false
                    return live.access_token == nil ? .refreshOnly(ownerOf(live)) : .present(ownerOf(live))
                }
                if raw == nil { return loadCredentials() }
                let live = try currentRecord()
                if credentialsUnavailable { return failedLoad() }
                if let live { return live.access_token == nil ? .refreshOnly(ownerOf(live)) : .present(ownerOf(live)) }
                return loadCredentials()
            } catch {
                noteCredentialFailure(error)
                credentialsUnavailable = true
                return failedLoad()
            }
        }
    }

    @discardableResult func loadCredentials() -> CredentialLoadState {
        mutation {
            if endingReservation != nil { return .unavailable }
            do {
                credentialDeviceLocked = false
                var raw = try readItem(credentialKey)
                if raw == nil {
                    // Only proven absence allows the old split slots to be consulted.
                    let old = try legacyCredentials()
                    guard let old else {
                        credentialsLoaded = true; credentialsUnavailable = false
                        record = nil; installedItem = nil
                        return .absent
                    }
                    raw = try writeCredentials(old)
                }
                let stored = try StoredCredentials.decode(raw!)
                let decoded = stored.mode == "none" ? try CredentialRecord.decode(stored.payload, apiBase: apiBase()) : nil
                if stored.mode == "pin", stored.duress_seal == nil { throw CredentialStorageError() }
                if stored.mode == "biometric" {
                    // A locked/unavailable Keychain key never becomes "no session".
                    try beforeCredentialRead()
                    guard try credentialKeyAvailable() else { throw CredentialStorageError() }
                }
                try cleanupLegacy()
                if decoded == nil, record != nil || heldPin != nil || lockKey != nil { bumpGeneration() }
                biometricMode = stored.mode == "biometric"; pinMode = stored.mode == "pin"
                credentialsLoaded = true; credentialsUnavailable = false
                installedItem = raw; record = decoded
                guard let decoded else { return .locked(stored.mode) }
                return decoded.access_token == nil ? .refreshOnly(ownerOf(decoded)) : .present(ownerOf(decoded))
            } catch {
                noteCredentialFailure(error)
                credentialsLoaded = true; credentialsUnavailable = true
                return failedLoad()
            }
        }
    }

    private func retireDurableIdentity() {
        bumpGeneration()
        record = nil; installedItem = nil
        credentialsUnavailable = true
    }

    private func ownerOf(_ value: CredentialRecord) -> RefreshOwner {
        RefreshOwner(generation: sessionGeneration, access: value.access_token, refresh: value.refresh_token,
                     sessionId: value.session_id, refreshGeneration: value.refresh_generation)
    }

    private func currentRecord() throws -> CredentialRecord? {
        if endingReservation != nil { return nil }
        if !credentialsLoaded { loadCredentials() }
        if credentialsUnavailable { return nil }
        if let raw = try readItem(credentialKey) {
            let stored = try StoredCredentials.decode(raw)
            if stored.mode == "none" {
                if installedItem == raw, let record { return record }
                let next = try CredentialRecord.decode(stored.payload, apiBase: apiBase())
                record = next; installedItem = raw
                return next
            }
        }
        return record
    }

    private func owns(_ owner: RefreshOwner, _ value: CredentialRecord) -> Bool {
        sessionGeneration == owner.generation && matchesCredential(owner, value)
    }

    private func matchesCredential(_ owner: RefreshOwner, _ value: CredentialRecord) -> Bool {
        value.refresh_token == owner.refresh && value.session_id == owner.sessionId && value.refresh_generation == owner.refreshGeneration
    }

    private struct CredentialSnapshot: CustomStringConvertible, CustomDebugStringConvertible {
        let generation: Int
        let raw: String
        let stored: StoredCredentials
        let value: CredentialRecord
        let pin: (generation: Int, pin: String)?
        let key: (generation: Int, key: SymmetricKey)?
        let current: Bool
        let replacementSid: String?
        var description: String { "CredentialSnapshot([redacted])" }
        var debugDescription: String { description }
    }

    private func snapshot(_ owner: RefreshOwner, replacement: Bool) throws -> CredentialSnapshot? {
        try mutation {
            if credentialsUnavailable { throw CredentialStorageError() }
            guard let value = try currentRecord(), owns(owner, value),
                  !replacement || credentialChangeGeneration == owner.generation else { return nil }
            guard let raw = try readItem(credentialKey) else { return nil }
            return CredentialSnapshot(generation: sessionGeneration, raw: raw,
                stored: try StoredCredentials.decode(raw), value: value, pin: heldPin, key: lockKey, current: raw == installedItem, replacementSid: credentialChangeSessionId)
        }
    }

    // Off-lock PBKDF2/decrypt. Recover ambiguous commits before selecting a predecessor/ID.
    private func decodeSnapshot(_ s: CredentialSnapshot) throws -> CredentialRecord {
        if s.current { return s.value }
        var decoded: CredentialRecord
        switch s.stored.mode {
        case "none": decoded = try CredentialRecord.decode(s.stored.payload, apiBase: apiBase())
        case "pin":
            guard let pin = s.pin, pin.generation == s.generation,
                  let bytes = PinLock.open(pin.pin, s.stored.payload) else { throw CredentialStorageError() }
            decoded = try CredentialRecord.decodeUnlocked(String(decoding: bytes, as: UTF8.self), apiBase: apiBase())
        default:
            guard let key = s.key, key.generation == s.generation else { throw CredentialStorageError() }
            decoded = try CredentialRecord.decodeUnlocked(String(decoding: AppLock.open(key: key.key, s.stored.payload), as: UTF8.self), apiBase: apiBase())
        }
        if decoded.refresh_token == s.value.refresh_token, decoded.session_id == s.value.session_id,
           decoded.refresh_generation == s.value.refresh_generation { decoded.access_token = s.value.access_token }
        return decoded
    }

    private func attachVaultCustody(_ encodedRecordJson: String, fallbackCustody: String? = nil) -> String {
        guard let custody = VaultCustody.exportForAppLock() ?? fallbackCustody,
              var obj = (try? JSONSerialization.jsonObject(with: Data(encodedRecordJson.utf8))) as? [String: Any] else {
            return encodedRecordJson
        }
        obj["vault_custody"] = custody
        guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]),
              let out = String(data: data, encoding: .utf8) else {
            return encodedRecordJson
        }
        return out
    }

    private func extractVaultCustody(_ plaintext: String?) -> String? {
        guard let plaintext, plaintext.trimmingCharacters(in: .whitespacesAndNewlines).hasPrefix("{"),
              let obj = (try? JSONSerialization.jsonObject(with: Data(plaintext.utf8))) as? [String: Any],
              let custody = obj["vault_custody"] as? String, !custody.isEmpty else {
            return nil
        }
        return custody
    }

    private func matchesExpectedPlaintext(_ live: CredentialRecord, _ expectedPlaintext: String?) throws -> Bool {
        guard let expectedPlaintext else { return false }
        let liveEncoded = try live.encode(includeAccess: false)
        if liveEncoded == expectedPlaintext { return true }
        return (try? CredentialRecord.decodeUnlocked(expectedPlaintext, apiBase: apiBase()).encode(includeAccess: false)) == liveEncoded
    }

    private func sealSnapshot(_ s: CredentialSnapshot, _ next: CredentialRecord) throws -> StoredCredentials {
        let basePayload = try next.encode(includeAccess: s.stored.mode == "none")
        let payload = s.stored.mode == "none" ? basePayload : attachVaultCustody(basePayload)
        var stored = s.stored
        switch stored.mode {
        case "none": stored.payload = payload
        case "pin":
            guard let pin = s.pin, let blob = try pinResealer(pin.pin, stored.payload, payload) else { throw CredentialStorageError() }
            stored.payload = blob
        default:
            guard let key = s.key, let blob = try biometricResealer(key.key, stored.payload, payload) else { throw CredentialStorageError() }
            stored.payload = blob
        }
        return stored
    }

    private func commit(_ s: CredentialSnapshot, _ next: CredentialRecord, _ stored: StoredCredentials, replacement: Bool,
                        publishedPair: Bool = false, pendingRetry: Bool = false) throws -> Bool {
        try mutation {
            if sessionGeneration == s.generation, credentialsUnavailable { throw CredentialStorageError() }
            guard endingReservation == nil, sessionGeneration == s.generation, heldPin?.pin == s.pin?.pin, lockKey?.key == s.key?.key,
                  !replacement || credentialChangeGeneration == s.generation,
                  try readItem(credentialKey) == s.raw else { return false }
            let raw: String
            if pendingRetry { raw = s.raw } else { raw = try writeCredentials(stored) }
            installedItem = raw; record = next
            if publishedPair {
                refreshWait = nil
                refreshedAccessOwner = ownerOf(next)
            }
            return true
        }
    }

    func prepareRefresh(_ owner: RefreshOwner) async throws -> PendingRefresh? {
        while true {
            guard let s = try snapshot(owner, replacement: false) else { return nil }
            let current: CredentialRecord
            do { current = try await Task.detached { try self.decodeSnapshot(s) }.value }
            catch { if mutation({ sessionGeneration != owner.generation }) { return nil }; throw CredentialStorageError() }
            guard matchesCredential(owner, current) else {
                try mutation {
                    if sessionGeneration == s.generation, try readItem(credentialKey) == s.raw {
                        record = current; installedItem = s.raw
                    }
                }
                return nil
            }
            guard !current.refresh_superseded else { throw CredentialStorageError() }
            var next = current
            if next.pending_request_id == nil { next.pending_request_id = try requestIdFactory() }
            let finalNext = next
            let stored: StoredCredentials
            // TWIN: Android prepareRefresh. Reuse a durable pending operation's seal;
            // decoding and commit still revalidate its owner and canonical item.
            do { stored = try await Task.detached {
                if current.pending_request_id != nil { return s.stored }
                return try self.sealSnapshot(s, finalNext)
            }.value }
            catch { if mutation({ sessionGeneration != owner.generation }) { return nil }; throw CredentialStorageError() }
            try Task.checkCancellation()
            if try commit(s, next, stored, replacement: false, pendingRetry: current.pending_request_id != nil) {
                // Never while the change itself is on the wire: asking would rule it out.
                let asks = mutation { credentialChangeGeneration != owner.generation }
                return PendingRefresh(request: NativeRefreshRequest(refresh_token: next.refresh_token, request_id: next.pending_request_id!,
                                                                    change_id: asks ? next.pending_change_id : nil), owner: owner)
            }
            if refreshOwner() != owner { return nil }
        }
    }

    func pendingRefreshRequestId() -> String? { mutation { (try? currentRecord())?.pending_request_id } }
    func hasPendingRefresh() -> Bool { pendingRefreshRequestId() != nil }

    var onRefreshSignInRequired: (@Sendable () -> Void)?

    func requiresRefreshSignIn() -> Bool { mutation { (try? currentRecord())?.refresh_superseded == true } }

    func markRefreshSuperseded(_ owner: RefreshOwner) async throws -> Bool {
        guard let s = try snapshot(owner, replacement: false) else { return false }
        var current = try await Task.detached { try self.decodeSnapshot(s) }.value
        guard matchesCredential(owner, current) else { return false }
        current.refresh_superseded = true
        let next = current
        let stored = try await Task.detached { try self.sealSnapshot(s, next) }.value
        try Task.checkCancellation()
        let marked = try commit(s, next, stored, replacement: false)
        if marked { onRefreshSignInRequired?() }
        return marked
    }

    func refreshBaseMatches(_ base: String) -> Bool {
        (try? normalizedApiBase(base)) == (try? normalizedApiBase(apiBase()))
    }

    // Exactly one durable reread, never borrowing a different local login or sid.
    func newerDurableAccess(_ owner: RefreshOwner) -> RefreshResult? {
        mutation {
            guard case let .present(current) = credentialState(), current.generation == owner.generation,
                  current.sessionId == owner.sessionId, current != owner, current.access != owner.access,
                  !hasPendingRefresh(), !requiresRefreshSignIn(), let access = current.access else { return nil }
            return .refreshed(access)
        }
    }

    private func publishPair(_ owner: RefreshOwner, _ pair: TokenPair, replacement: Bool, changeId: String? = nil) async throws -> Bool {
        let received = try CredentialRecord.fromPair(pair, apiBase: apiBase())
        while true {
            guard let s = try snapshot(owner, replacement: replacement) else { return false }
            let current: CredentialRecord
            do { current = try await Task.detached { try self.decodeSnapshot(s) }.value }
            catch { if mutation({ sessionGeneration != owner.generation }) { return false }; throw CredentialStorageError() }
            guard matchesCredential(owner, current) else {
                try mutation {
                    if sessionGeneration == s.generation, try readItem(credentialKey) == s.raw {
                        record = current; installedItem = s.raw
                    }
                }
                return false
            }
            // A refresh that did not ask about a pending password change leaves it pending.
            let settles = replacement || changeId == current.pending_change_id
            var kept = received
            if !settles { kept.pending_change_id = current.pending_change_id }
            let incoming = kept
            let recovered = changeId != nil && settles && incoming.session_id != nil &&
                incoming.session_id != current.session_id && incoming.refresh_generation == 0
            if current.session_id != nil, !recovered {
                let valid: Bool
                if replacement { valid = incoming.session_id != nil && incoming.session_id != s.replacementSid && incoming.refresh_generation == 0 &&
                    (incoming.session_id != current.session_id ||
                        (current.refresh_generation == 0 && incoming.refresh_token == current.refresh_token)) }
                else { valid = try isSameSessionSuccessor(current, pair) }
                guard valid else { throw CredentialStorageError() }
            } else if replacement, incoming.session_id != nil, incoming.refresh_generation != 0 { throw CredentialStorageError() }
            let stored: StoredCredentials
            do { stored = try await Task.detached { try self.sealSnapshot(s, incoming) }.value }
            catch { if mutation({ sessionGeneration != owner.generation }) { return false }; throw CredentialStorageError() }
            try Task.checkCancellation()
            if try commit(s, incoming, stored, replacement: replacement, publishedPair: true) { return true }
            if refreshOwner() != owner { return false }
        }
    }

    /// A new sign-in. Refreshes and password changes keep their login: ``publishPair``.
    ///
    /// `login` is the login the round began under, read before its first request: an answer that
    /// lands after another login began or ended is refused with `CancellationError`. Whatever an
    /// earlier login left on the phone goes first, so nothing carries over; a duress unlock is the
    /// one session end that leaves it there. Returns the login this one is.
    /// TWIN: Android TokenStore.save.
    @discardableResult func save(_ tokens: TokenPair, login: Int? = nil) throws -> Int {
        try mutation {
            if let login { try withLogin(login) }
            let next = try CredentialRecord.fromPair(tokens, apiBase: apiBase())
            // "Any" must not come to mean the session about to be stored.
            if condemned == Self.anyCredential { condemned = try readableFingerprint() }
            loginEnded()
            // Before the credential: a stop in between leaves the old login with less, never the new
            // one with something of the old.
            wipeLogin(newSignIn: true)
            var written = false
            let raw: String
            do {
                raw = try writeCredentials(StoredCredentials(mode: "none", payload: next.encode(includeAccess: true)), durableTransition: {
                    written = true
                    condemned = nil
                    reminderPublication.retireIdentity()
                    retireDurableIdentity()
                })
            } catch {
                // Written but not confirmed: a sign-in that failed must leave no session behind.
                if written { clearValue() }
                throw error
            }
            record = next; installedItem = raw
            credentialsLoaded = true; credentialsUnavailable = false
            biometricMode = false; pinMode = false
            AppLock.deleteKey()
            return loginCount
        }
    }

    func clear() {
        notifySessionEnding()
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        clearValue()
    }

    /// ``clear()``, only while `login` is still the current one. False, and nothing cleared, otherwise.
    /// TWIN: Android TokenStore.clearLogin.
    func clearLogin(_ login: Int) -> Bool {
        if loginGeneration() != login { return false }
        notifySessionEnding()
        return mutation {
            if loginCount != login { return false }
            clearValue()
            return true
        }
    }

    /// Caller holds sessionMutationLock and has already fired the session-ending hook.
    private func clearValue() {
        reminderPublication.retireIdentity()
        bumpGeneration()
        loginEnded()
        record = nil; installedItem = nil
        biometricMode = false
        pinMode = false
        AppLock.deleteKey()
        condemned = removeCredentials() ? nil : storedFingerprint() ?? Self.anyCredential
        credentialsLoaded = true; credentialsUnavailable = condemned != nil
        wipeLogin()
    }

    private func storedFingerprint() -> String? {
        guard case let .present(data) = credentialReader(credentialKey) else { return nil }
        return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    /// The store failed. When what it holds is an ended session still to be removed, nobody is
    /// signed in. TWIN: Android failedLoad.
    private func failedLoad() -> CredentialLoadState {
        guard let ended = condemned, let stored = try? readableFingerprint() ?? ended,
              ended == Self.anyCredential || stored == ended else { return .unavailable }
        return .absent
    }

    private func finishRemoval() throws {
        guard let ended = condemned else { return }
        // A sign-in stored since is another credential, and stays.
        if try ended == Self.anyCredential || (readableFingerprint() ?? ended) == ended {
            guard removeCredentials() else { throw CredentialStorageError() }
        }
        condemned = nil
    }

    /// Nil only when nothing is stored: an item that cannot be read may be a newer sign-in.
    private func readableFingerprint() throws -> String? {
        if credentialReader(credentialKey) == .absent { return nil }
        guard let stored = storedFingerprint() else { throw CredentialStorageError() }
        return stored
    }

    /// Every slot is tried; false when one could not be removed.
    private func removeCredentials() -> Bool {
        ([credentialKey] + legacyAccounts).map(credentialRemover).allSatisfy { $0 }
    }

    /// What one login leaves on the phone besides its credential. Shared by sign-out and ``save(_:login:)``.
    private func wipeLogin(newSignIn: Bool = false) {
        // The device-local copies of DECRYPTED content go with the session — the twin of web
        // `clearTokens()` → `clearLocalPHI()` and of Android `TokenStore.clear()`. Signing out
        // (or a rejected session, via `clearBlocking()`) must not leave an in-progress workout
        // in plaintext for the next person holding the phone.
        WidgetSnapshotStore.clear()
        LocalPHI.clearAll()
        // The on-device CGM credentials and the key that seals them.
        CgmCrypto.deleteKey()
        KeychainStore.remove(cgmCredsKey)
        VaultCustody.clearAll(newSignIn: newSignIn)
        // Mirror the Android dataStore.clear(): every session pref goes. The server URL
        // is deliberately NOT here (Network owns it — logging out keeps the server), and neither
        // are the `bg_*` Data & background settings — device data policy, not session state, so
        // logging out must not silently re-enable syncing over mobile data for whoever signs in
        // next on this phone (the Android twin preserves them across clear() for the same reason).
        for key in [
            bioEnabledKey, pinEnabledKey, lockTimeoutKey, bioPromptShownKey, sourceIdKey,
            lastSyncKey, healthCatchUpKey, healthGrantedKey, themeKey, accentKey, highContrastKey,
            widgetSnapshotKey, shownNotesKey, scheduledDosesKey,
            gettingStartedDoneKey, cgmConnectedKey, cgmRegionKey, cgmMemberKey, cgmPatientKey,
            cgmSourceIdKey, cgmWatermarkKey, cgmLastSyncKey, cgmLastErrorKey, cgmReadingCountKey,
        ] {
            defaults.removeObject(forKey: key)
        }
    }

    func accessToken() -> String? {
        mutation { (try? currentRecord())?.access_token }
    }

    func refreshToken() -> String? {
        mutation { (try? currentRecord())?.refresh_token }
    }

    /// Lock on + memory wiped (locked) → false. Intentional: a background task can't
    /// authenticate while locked; it no-ops until the next unlock repopulates `record`.
    func hasSession() -> Bool { accessToken() != nil }

    private func credentialMode() -> String? {
        mutation {
            if credentialsUnavailable { return "unavailable" }
            do {
                if let raw = try readItem(credentialKey) {
                    let stored = try StoredCredentials.decode(raw)
                    if stored.mode == "none" { _ = try CredentialRecord.decode(stored.payload, apiBase: apiBase()) }
                    if stored.mode == "pin", stored.duress_seal == nil { throw CredentialStorageError() }
                    return stored.mode
                }
                return try legacyCredentials()?.mode
            } catch {
                noteCredentialFailure(error)
                return "unavailable"
            }
        }
    }
    func biometricEnabled() -> Bool { ["biometric", "unavailable"].contains(credentialMode() ?? "none") }
    func lockArmed() -> Bool {
        let mode = credentialMode()
        return mode == "unavailable" || (mode == "biometric" && AppLock.keyExists())
    }
    func sealedRefresh() -> String? {
        mutation { (try? readItem(credentialKey)).flatMap { try? StoredCredentials.decode($0) }.flatMap { $0.mode == "biometric" ? $0.payload : nil } }
    }
    func pinLockEnabled() -> Bool { ["pin", "unavailable"].contains(credentialMode() ?? "none") }
    func pinLockArmed() -> Bool {
        mutation {
            let mode = credentialMode()
            if mode == "unavailable" { return true }
            guard mode == "pin" else { return false }
            do {
                if let raw = try readItem(credentialKey) { return try StoredCredentials.decode(raw).duress_seal != nil }
                return try legacyCredentials()?.duress_seal != nil
            } catch { return true }
        }
    }
    func pinSealedRefresh() -> String? {
        mutation { (try? readItem(credentialKey)).flatMap { try? StoredCredentials.decode($0) }.flatMap { $0.mode == "pin" ? $0.payload : nil } }
    }
    func pinDuressBlob() -> String? {
        mutation { (try? readItem(credentialKey)).flatMap { try? StoredCredentials.decode($0).duress_seal } }
    }

    func credentialsToSeal(_ owner: RefreshOwner) -> String? {
        do {
            guard let s = try snapshot(owner, replacement: false) else {
                return mutation {
                    guard let current = try? currentRecord(), owns(owner, current),
                          let encoded = try? current.encode(includeAccess: false) else { return nil }
                    return attachVaultCustody(encoded)
                }
            }
            let current = try decodeSnapshot(s) // PBKDF2 outside mutation lock.
            return try mutation {
                guard sessionGeneration == s.generation, try readItem(credentialKey) == s.raw else { return nil }
                record = current; installedItem = s.raw
                return attachVaultCustody(try current.encode(includeAccess: false))
            }
        } catch { return nil }
    }
    func rotationReady(_ owner: RefreshOwner) -> Bool {
        mutation {
            guard !credentialsUnavailable, record?.refresh_superseded != true,
                  (try? readItem(credentialKey)) == installedItem,
                  sessionGeneration == owner.generation else { return false }
            return !lockMode || (pinMode && heldPin?.generation == sessionGeneration) ||
                (biometricMode && lockKey?.generation == sessionGeneration)
        }
    }

    func enableBiometric(_ sealedBlob: String, lockKey: SymmetricKey? = nil,
                         expectedOwner: RefreshOwner? = nil, expectedPlaintext: String? = nil) throws {
        try mutation {
            guard let live = try currentRecord(), try readItem(credentialKey) == installedItem else { throw CredentialStorageError() }
            if let expectedOwner {
                guard owns(expectedOwner, live), try matchesExpectedPlaintext(live, expectedPlaintext) else { throw CredentialStorageError() }
            }
            let raw = try writeCredentials(StoredCredentials(mode: "biometric", payload: sealedBlob), durableTransition: retireDurableIdentity)
            if let lockKey { self.lockKey = (sessionGeneration, lockKey) }
            installedItem = raw; record = live
            biometricMode = true; pinMode = false; credentialsUnavailable = false
            VaultCustody.deleteHardwareBackgroundWrap()
        }
    }

    func enablePinLock(_ realSealed: String, _ duressSealed: String, realPin: String? = nil,
                       expectedOwner: RefreshOwner? = nil, expectedPlaintext: String? = nil) throws {
        try mutation {
            guard let live = try currentRecord(), try readItem(credentialKey) == installedItem else { throw CredentialStorageError() }
            if let expectedOwner {
                guard owns(expectedOwner, live), try matchesExpectedPlaintext(live, expectedPlaintext) else { throw CredentialStorageError() }
            }
            let raw = try writeCredentials(StoredCredentials(mode: "pin", payload: realSealed, duress_seal: duressSealed), durableTransition: retireDurableIdentity)
            if let realPin { heldPin = (sessionGeneration, realPin) }
            installedItem = raw; record = live
            pinMode = true; biometricMode = false; credentialsUnavailable = false
            AppLock.deleteKey()
            VaultCustody.deleteHardwareBackgroundWrap()
        }
    }

    private func disableLock(_ mode: String) throws -> Bool {
        while true {
            guard let owner = refreshOwner(), let s = try snapshot(owner, replacement: false), s.stored.mode == mode else { return false }
            let live = try decodeSnapshot(s) // No PIN work under mutation lock.
            let committed = try mutation {
                guard !credentialsUnavailable, sessionGeneration == s.generation, heldPin?.pin == s.pin?.pin, lockKey?.key == s.key?.key,
                      try readItem(credentialKey) == s.raw else { return false }
                let raw = try writeCredentials(StoredCredentials(mode: "none", payload: live.encode(includeAccess: true)), durableTransition: retireDurableIdentity)
                record = live; installedItem = raw
                pinMode = false; biometricMode = false; credentialsUnavailable = false
                AppLock.deleteKey()
                VaultCustody.persistCurrentHardwareWrap()
                return true
            }
            if committed { return true }
            if refreshOwner() != owner { return false }
        }
    }
    @discardableResult func disableBiometric() throws -> Bool { try disableLock("biometric") }
    @discardableResult func disablePinLock() throws -> Bool { try disableLock("pin") }

    // No diagnostic representation of this credential-bearing ceremony proof. TWIN: Android.
    struct UnlockProof: CustomStringConvertible, CustomDebugStringConvertible {
        fileprivate let generation: Int
        fileprivate let raw: String
        fileprivate let stored: StoredCredentials
        var payload: String { stored.payload }
        var duressSeal: String? { stored.duress_seal }
        var description: String { "UnlockProof([redacted])" }
        var debugDescription: String { description }
    }

    func beginUnlock() throws -> UnlockProof {
        try mutation {
            do {
                if !credentialsLoaded { loadCredentials() }
                guard let raw = try readItem(credentialKey) else { throw CredentialStorageError() }
                let stored = try StoredCredentials.decode(raw)
                guard stored.mode != "none" else { throw CredentialStorageError() }
                return UnlockProof(generation: sessionGeneration, raw: raw, stored: stored)
            } catch {
                noteCredentialFailure(error)
                throw error
            }
        }
    }

    // TWIN: Android unlockCredentials. Proof predates the biometric/PIN ceremony.
    func unlockCredentials(_ plaintext: String, proof: UnlockProof, pin: String? = nil, biometricKey: SymmetricKey? = nil) async throws {
        var decoded = try CredentialRecord.decodeUnlocked(plaintext, apiBase: apiBase())
        decoded.access_token = nil
        let snapshot: (Int, String, StoredCredentials) = try mutation {
            guard sessionGeneration == proof.generation, try readItem(credentialKey) == proof.raw else { throw CredentialStorageError() }
            return (proof.generation, proof.raw, proof.stored)
        }
        var custodyFromPin: String? = nil
        if snapshot.2.mode == "pin" {
            guard let pin else { throw CredentialStorageError() }
            let actual = await Task.detached { PinLock.open(pin, snapshot.2.payload) }.value
            guard let actual else { throw CredentialStorageError() }
            let actualStr = String(decoding: actual, as: UTF8.self)
            guard try CredentialRecord.decodeUnlocked(actualStr, apiBase: apiBase()).encode(includeAccess: false) == decoded.encode(includeAccess: false)
            else { throw CredentialStorageError() }
            custodyFromPin = extractVaultCustody(actualStr)
        }
        let custodyToRestore = custodyFromPin ?? extractVaultCustody(plaintext)
        try mutation {
            guard sessionGeneration == snapshot.0, try readItem(credentialKey) == snapshot.1 else { throw CredentialStorageError() }
            try cleanupLegacy()
            bumpGeneration(sameLogin: true)
            record = decoded; installedItem = snapshot.1
            pinMode = snapshot.2.mode == "pin"; biometricMode = snapshot.2.mode == "biometric"
            if let pin, pinMode { heldPin = (sessionGeneration, pin) }
            if let biometricKey { lockKey = (sessionGeneration, biometricKey) }
            credentialsLoaded = true; credentialsUnavailable = false
            VaultCustody.restoreFromAppLock(custodyToRestore)
        }
    }

    // Legacy test helper; an adopted opaque record keeps its metadata.
    func setMemoryTokens(_ accessToken: String?, _ refreshToken: String?, lockKey: SymmetricKey? = nil) {
        mutation {
            let previous = try? currentRecord()
            let next: CredentialRecord?
            if let previous, previous.refresh_token == refreshToken {
                var value = previous; value.access_token = accessToken; next = value
            } else if previous?.session_id != nil {
                preconditionFailure("Use unlockCredentials for an opaque record")
            } else if let refreshToken {
                var value = try? CredentialRecord.decodeUnlocked(refreshToken, apiBase: apiBase())
                value?.access_token = accessToken; next = value
            } else { next = nil }
            bumpGeneration()
            record = next
            if let lockKey { self.lockKey = (sessionGeneration, lockKey) }
            credentialsLoaded = true; credentialsUnavailable = false
        }
    }

    func clearMemory(sessionEnding: Bool = false) {
        if sessionEnding { notifySessionEnding() }
        mutation {
            reminderPublication.retireIdentity(keepingNeutralDoses: !sessionEnding)
            let open = record != nil || coversLogin
            bumpGeneration(sameLogin: !sessionEnding)
            coversLogin = open && !sessionEnding
            if sessionEnding { loginEnded() }
            record = nil
            VaultCustody.lockInMemory()
        }
    }

    // Compatibility helper; production hands over the PIN before finishUnlock.
    @discardableResult func resealPinRefresh(_ pin: String) async throws -> Bool {
        guard let owner = refreshOwner() else { return false }
        let s: (Int, String, StoredCredentials)? = try mutation {
            guard let raw = try readItem(credentialKey) else { return nil }
            let stored = try StoredCredentials.decode(raw)
            return stored.mode == "pin" ? (sessionGeneration, raw, stored) : nil
        }
        guard let s else { return false }
        let opened = await Task.detached { PinLock.open(pin, s.2.payload) }.value
        guard opened != nil else {
            mutation { if sessionGeneration == s.0 { heldPin = nil } }
            return false
        }
        try mutation {
            if sessionGeneration == s.0, try readItem(credentialKey) == s.1 { heldPin = (sessionGeneration, pin) }
        }
        guard owner.access != nil, let snapshot = try snapshot(owner, replacement: false) else { return false }
        let stored = try await Task.detached { try self.sealSnapshot(snapshot, snapshot.value) }.value
        return try commit(snapshot, snapshot.value, stored, replacement: false)
    }

    func biometricPromptShown() -> Bool { pref(bioPromptShownKey) == "true" }

    func setBiometricPromptShown() { setPref(bioPromptShownKey, "true") }

    func lockTimeoutMinutes() -> Int { pref(lockTimeoutKey).flatMap(Int.init) ?? 1 }

    func setLockTimeoutMinutes(_ minutes: Int) { setPref(lockTimeoutKey, String(minutes)) }

    func healthSourceId() -> String? { pref(sourceIdKey) }
    func setHealthSourceId(_ id: String) { setPref(sourceIdKey, id) }

    /// Forget the cached health-store source id (e.g. after the server reports it 404 —
    /// deleted from the Import data page's "Remove" button) so `ensureSource` recreates one on
    /// the next sync instead of reusing a dead id forever.
    func clearHealthSourceId() { setPref(sourceIdKey, nil) }
    func lastSync() -> String? { pref(lastSyncKey) }
    func setLastSync(_ iso: String) { setPref(lastSyncKey, iso) }
    func clearLastSync() { setPref(lastSyncKey, nil) }

    /// What a health sync has left to send besides the last days.
    func healthCatchUp() -> HealthCatchUp? {
        pref(healthCatchUpKey).flatMap { try? JSONDecoder().decode(HealthCatchUp.self, from: Data($0.utf8)) }
    }
    func setHealthCatchUp(_ state: HealthCatchUp) {
        setPref(healthCatchUpKey, (try? JSONEncoder().encode(state)).map { String(decoding: $0, as: UTF8.self) })
    }

    /// Whether health-store access was confirmed granted on a prior check — armed while we
    /// hold access, so a later loss (revoked in system settings, or reset by an OS/app update)
    /// can be detected and surfaced once as a notification.
    func healthGranted() -> Bool { pref(healthGrantedKey) == "1" }
    func setHealthGranted(_ on: Bool) { setPref(healthGrantedKey, on ? "1" : "0") }

    // --- On-device CGM (LibreView) connection state ---

    func cgmConnected() -> Bool { pref(cgmConnectedKey) == "1" }
    func cgmSealedCreds() -> String? { KeychainStore.get(cgmCredsKey) }
    func cgmRegion() -> String? { pref(cgmRegionKey) }
    func cgmMemberId() -> String? { pref(cgmMemberKey) }
    func cgmPatientId() -> String? { pref(cgmPatientKey) }
    func setCgmPatientId(_ id: String) { setPref(cgmPatientKey, id) }
    func cgmSourceId() -> String? { pref(cgmSourceIdKey) }
    func setCgmSourceId(_ id: String) { setPref(cgmSourceIdKey, id) }

    /// Forget the cached CGM source id (e.g. after the server reports it 404 — deleted from the
    /// Import data page's "Remove" button) so `ensureCgmSource` recreates one on the next sync
    /// instead of reusing a dead id forever.
    func clearCgmSourceId() { setPref(cgmSourceIdKey, nil) }
    func cgmWatermark() -> Int64? { pref(cgmWatermarkKey).flatMap(Int64.init) }
    func setCgmWatermark(_ millis: Int64) { setPref(cgmWatermarkKey, String(millis)) }
    func cgmLastSync() -> String? { pref(cgmLastSyncKey) }
    func setCgmLastSync(_ iso: String) { setPref(cgmLastSyncKey, iso) }
    func cgmLastError() -> String? { pref(cgmLastErrorKey) }
    func setCgmLastError(_ msg: String?) { setPref(cgmLastErrorKey, msg) }
    func cgmReadingCount() -> Int { pref(cgmReadingCountKey).flatMap(Int.init) ?? 0 }
    func addCgmReadingCount(_ n: Int) {
        setPref(cgmReadingCountKey, String((pref(cgmReadingCountKey).flatMap(Int.init) ?? 0) + n))
    }

    func setCgmRegion(_ region: String?) {
        setPref(cgmRegionKey, isNullOrBlank(region) ? nil : region)
    }

    /// Persist a fresh connection: the sealed credentials + which person + resolved region.
    /// Resets the dedup watermark, status and counter so re-connecting starts clean.
    func saveCgmConnection(_ sealed: String, _ region: String?, _ memberId: String, _ patientId: String) {
        KeychainStore.set(sealed, for: cgmCredsKey)
        setPref(cgmConnectedKey, "1")
        setPref(cgmMemberKey, memberId)
        setPref(cgmPatientKey, patientId)
        setPref(cgmReadingCountKey, "0")
        setPref(cgmWatermarkKey, nil)
        setPref(cgmLastErrorKey, nil)
        setPref(cgmSourceIdKey, nil)
        setPref(cgmRegionKey, isNullOrBlank(region) ? nil : region)
    }

    /// Forget the CGM connection (disconnect) — wipes the sealed blob, state, and sealing key.
    func clearCgm() {
        CgmCrypto.deleteKey()
        KeychainStore.remove(cgmCredsKey)
        for key in [cgmConnectedKey, cgmRegionKey, cgmMemberKey, cgmPatientKey, cgmSourceIdKey,
                    cgmWatermarkKey, cgmLastSyncKey, cgmLastErrorKey, cgmReadingCountKey] {
            defaults.removeObject(forKey: key)
        }
    }

    // --- Data & background settings (see Data/BackgroundPolicy.swift) ---

    /// "Sync only on Wi-Fi". Absent ⇒ **false**: syncing over mobile data is the behaviour every
    /// install has today, so only an explicit "true" narrows it.
    func bgWifiOnly() -> Bool { pref(bgWifiOnlyKey) == "true" }

    func setBgWifiOnly(_ on: Bool) { setPref(bgWifiOnlyKey, on ? "true" : "false") }

    /// Whether the periodic HealthKit sync may run. Absent ⇒ **true** (it runs today); only an
    /// explicit "false" stops it, so a missing pref can never silently strand someone's vitals.
    func bgJobHealthEnabled() -> Bool { pref(bgJobHealthKey) != "false" }

    func setBgJobHealth(_ on: Bool) { setPref(bgJobHealthKey, on ? "true" : "false") }

    func themeMode() -> String? { pref(themeKey) }
    func setThemeMode(_ mode: String) { setPref(themeKey, mode) }
    func accent() -> String? { pref(accentKey) }
    func setAccent(_ value: String) { setPref(accentKey, value) }
    func highContrast() -> Bool { pref(highContrastKey) == "1" }
    func setHighContrast(_ on: Bool) { setPref(highContrastKey, on ? "1" : "0") }
    func widgetSnapshot() -> String? { pref(widgetSnapshotKey) }
    func setWidgetSnapshot(_ json: String) { setPref(widgetSnapshotKey, json) }

    /// Drop the cached widget snapshot so home-screen widgets can't show stale real data —
    /// used when a duress PIN opens the decoy.
    func clearWidgetSnapshot() { setPref(widgetSnapshotKey, nil) }

    // Import candidates only; never session defaults.
    func readLegacyFormatPreferences() -> LegacyFormatPreferences? {
        legacyFormatPreferences(pref(dateStyleKey) ?? defaults.string(forKey: "dm.date_style"),
            pref(timeStyleKey) ?? defaults.string(forKey: "dm.time_style"))
    }
    func discardLegacyFormatPreferences() {
        setPref(dateStyleKey, nil); setPref(timeStyleKey, nil)
        defaults.removeObject(forKey: "dm.date_style"); defaults.removeObject(forKey: "dm.time_style")
    }

    /// Ids of notifications already surfaced as device notifications (dedupe).
    func shownNotificationIds() -> Set<String> {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        return Set(pref(shownNotesKey)?.split(separator: ",").map(String.init).filter { !$0.isEmpty } ?? [])
    }

    func addShownNotificationIds(_ ids: [String]) {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        let current = pref(shownNotesKey)?.split(separator: ",").map(String.init).filter { !$0.isEmpty } ?? []
        // keep the most recent 500 so the set can't grow unbounded
        var seen = Set<String>()
        let merged = (current + ids).filter { seen.insert($0).inserted }
        setPref(shownNotesKey, merged.suffix(500).joined(separator: ","))
    }

    func removeShownNotificationIds(_ ids: [String]) {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        let left = (pref(shownNotesKey) ?? "").split(separator: ",").map(String.init).filter { !ids.contains($0) }
        setPref(shownNotesKey, left.isEmpty ? nil : left.joined(separator: ","))
    }

    func clearShownNotificationIds() {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        setPref(shownNotesKey, nil)
    }

    /// Doses handed to the system ahead of time (Notify/DoseNotices.swift), by notice id. Opaque item
    /// ids and times only: no name, dose or person. Written by ReminderPublication alone.
    func scheduledDoses() -> [String: ScheduledDose] {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        var out: [String: ScheduledDose] = [:]
        for entry in (pref(scheduledDosesKey) ?? "").split(separator: ";") {
            let parts = entry.split(separator: ",")
            guard parts.count == 7, let atMs = Int64(parts[1]), let cover = Int(parts[3]), let skips = Int(parts[6]) else { continue }
            out[String(parts[0])] = ScheduledDose(atMs: atMs, neutral: parts[2] == "1", cover: cover,
                                                       zone: String(parts[4]), skips: skips, takenDown: parts[5] == "1")
        }
        return out
    }

    func setScheduledDoses(_ doses: [String: ScheduledDose]) {
        sessionMutationLock.lock(); defer { sessionMutationLock.unlock() }
        let raw = doses.map { id, dose in
            "\(id),\(dose.atMs),\(dose.neutral ? 1 : 0),\(dose.cover),\(dose.zone),\(dose.takenDown ? 1 : 0),\(dose.skips)"
        }.joined(separator: ";")
        setPref(scheduledDosesKey, raw.isEmpty ? nil : raw)
    }

    /// Has [userId] dismissed (or finished) the getting-started wizard?
    func gettingStartedDismissed(_ userId: String) -> Bool {
        pref(gettingStartedDoneKey)?.split(separator: ",").map(String.init).contains(userId) ?? false
    }

    func dismissGettingStarted(_ userId: String) {
        let current = pref(gettingStartedDoneKey)?.split(separator: ",").map(String.init).filter { !$0.isEmpty } ?? []
        var seen = Set<String>()
        let merged = (current + [userId]).filter { seen.insert($0).inserted }
        setPref(gettingStartedDoneKey, merged.joined(separator: ","))
    }

    // Kotlin's *Blocking helpers existed for OkHttp's synchronous interceptor threads;
    // on iOS the primary functions are already synchronous, so these are aliases kept
    // for 1:1 call-site parity. Lock on → read straight from memory.
    func accessBlocking() -> String? { accessToken() }
    func refreshBlocking() -> String? { refreshToken() }
    func saveBlocking(_ tokens: TokenPair) throws { try save(tokens) }
    func clearBlocking(_ refusal: RefreshRefusal = .unknown) {
        _ = endRejectedSession(nil, refusal)
    }

    /// Cleanup already completed through endRejectedSession; notify outside the mutation lock.
    /// TWIN: Android sessionRejections.
    private func announceRejection(_ refusal: RefreshRefusal) {
        sessionRejectionLock.lock()
        let handler = sessionRejectionHandler
        sessionRejectionLock.unlock()
        handler?(refusal)
    }
}

/// One caller's wait on a refresh flight, resumed exactly once: by the flight's answer or by the
/// caller's own cancellation, whichever comes first. A bare `await flight.value` ignores the
/// waiter's cancellation and would hold it for the whole POST.
private final class RefreshWaiter: @unchecked Sendable {
    private enum State {
        case waiting
        case seated(CheckedContinuation<TokenStore.RefreshResult?, Never>)
        case settled(TokenStore.RefreshResult?)
    }

    private let lock = NSLock()
    private var state = State.waiting

    static func wait(for flight: Task<TokenStore.RefreshResult, Never>) async throws -> TokenStore.RefreshResult {
        let waiter = RefreshWaiter()
        Task { waiter.settle(await flight.value) }
        let result = await withTaskCancellationHandler {
            await withCheckedContinuation { waiter.seat($0) }
        } onCancel: {
            waiter.settle(nil)
        }
        guard let result else { throw CancellationError() }
        return result
    }

    private func seat(_ continuation: CheckedContinuation<TokenStore.RefreshResult?, Never>) {
        lock.lock()
        if case .settled(let result) = state {
            lock.unlock()
            continuation.resume(returning: result)
            return
        }
        state = .seated(continuation)
        lock.unlock()
    }

    /// nil means the waiter was cancelled. Only the first call counts.
    private func settle(_ result: TokenStore.RefreshResult?) {
        lock.lock()
        switch state {
        case .settled:
            lock.unlock()
        case .waiting:
            state = .settled(result)
            lock.unlock()
        case .seated(let continuation):
            state = .settled(result)
            lock.unlock()
            continuation.resume(returning: result)
        }
    }
}
