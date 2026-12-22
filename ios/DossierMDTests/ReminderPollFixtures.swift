import Foundation
import Combine
import CryptoKit
import UserNotifications
import XCTest
@testable import DossierMD

enum PollStage: CaseIterable, Sendable { case authorization, session, widgets, feed, add }
enum Exit: CaseIterable { case signOut, lock, familySwitch, duress }

/// A one-shot gate. Release may win entry; cancellation never releases owned work.
final class Parked<Value: Sendable>: @unchecked Sendable {
    let entered: XCTestExpectation
    private let lock = NSLock()
    private var waiting: ((Value) -> Void)?
    private var released: Value?

    init(_ description: String) { entered = XCTestExpectation(description: description) }

    func wait() async -> Value {
        await withCheckedContinuation { continuation in
            hold { continuation.resume(returning: $0) }
        }
    }

    func hold(_ completion: @escaping (Value) -> Void) {
        lock.lock()
        if let released {
            lock.unlock()
            entered.fulfill()
            completion(released)
        } else {
            precondition(waiting == nil)
            waiting = completion
            // Signal only after storing the callback, while release is excluded.
            entered.fulfill()
            lock.unlock()
        }
    }

    func release(_ value: Value) {
        lock.lock()
        guard released == nil else { lock.unlock(); return }
        released = value
        let completion = waiting
        waiting = nil
        lock.unlock()
        completion?(value)
    }
}

/// Callback-style OS substitute, including synchronous completions. Never touches the live center.
final class ReminderPollDelivery: @unchecked Sendable {
    private let lock = NSLock()
    private var attempts: [String] = []
    private var pending: [String: UNNotificationRequest] = [:]
    private var delivered: [String: UNNotificationRequest] = [:]
    private var rejected: Set<String> = []
    private var addGate: Parked<Void>?
    private var enumerationGate: Parked<Void>?
    private var removals: [String] = []
    private var clears = 0
    private var nextClear: XCTestExpectation?
    private var sameIdWait: XCTestExpectation?
    private var ownedGates: [Parked<Void>] = []

    init(addGate: Parked<Void>? = nil) {
        self.addGate = addGate
        if let addGate { ownedGates.append(addGate) }
    }

    var delivery: ReminderDelivery {
        ReminderDelivery(
            add: { [self] request, completion in add(request, completion) },
            remove: { [self] ids in remove(ids) },
            clear: { [self] in clear() },
            clearDelivered: { [self] in lock.lock(); defer { lock.unlock() }; delivered.removeAll() },
            deliveredRequests: { [self] completion in enumerate(completion) },
            pendingRequests: { [self] completion in completion(pendingRequests) },
            waitingForSameId: { [self] _ in
                lock.lock(); defer { lock.unlock() }
                sameIdWait?.fulfill()
                sameIdWait = nil
            }
        )
    }

    var addAttempts: [String] { lock.lock(); defer { lock.unlock() }; return attempts }
    var cancellationAttempts: [String] { lock.lock(); defer { lock.unlock() }; return removals }
    var clearCount: Int { lock.lock(); defer { lock.unlock() }; return clears }
    var pendingIds: Set<String> { lock.lock(); defer { lock.unlock() }; return Set(pending.keys) }
    var deliveredIds: Set<String> { lock.lock(); defer { lock.unlock() }; return Set(delivered.keys) }
    var deliveredRequests: [UNNotificationRequest] { lock.lock(); defer { lock.unlock() }; return Array(delivered.values) }
    /// The system reached a scheduled request's time.
    func fire(_ id: String) { lock.lock(); defer { lock.unlock() }; delivered[id] = pending.removeValue(forKey: id) }
    /// The person swiped it away.
    func dismiss(_ id: String) { lock.lock(); defer { lock.unlock() }; delivered.removeValue(forKey: id) }
    var pendingRequests: [UNNotificationRequest] { lock.lock(); defer { lock.unlock() }; return Array(pending.values) }

    func reject(_ ids: Set<String>) { lock.lock(); defer { lock.unlock() }; rejected = ids }
    func parkAdd(_ gate: Parked<Void>) { lock.lock(); defer { lock.unlock() }; addGate = gate; ownedGates.append(gate) }
    func parkEnumeration(_ gate: Parked<Void>) { lock.lock(); defer { lock.unlock() }; enumerationGate = gate; ownedGates.append(gate) }
    func expectClear(_ entered: XCTestExpectation) { lock.lock(); defer { lock.unlock() }; nextClear = entered }
    func expectSameIdWait(_ entered: XCTestExpectation) { lock.lock(); defer { lock.unlock() }; sameIdWait = entered }
    func seed(_ request: UNNotificationRequest) { lock.lock(); defer { lock.unlock() }; delivered[request.identifier] = request }
    func seedPending(_ request: UNNotificationRequest) { lock.lock(); defer { lock.unlock() }; pending[request.identifier] = request }

    func releaseGates() {
        lock.lock()
        let gates = ownedGates
        ownedGates = []
        lock.unlock()
        gates.forEach { $0.release(()) }
    }

    private func enumerate(_ completion: @escaping @Sendable ([UNNotificationRequest]) -> Void) {
        lock.lock()
        let requests = Array(delivered.values)
        let gate = enumerationGate
        enumerationGate = nil
        lock.unlock()
        if let gate { gate.hold { _ in completion(requests) } } else { completion(requests) }
    }

    private func add(_ request: UNNotificationRequest, _ completion: @escaping (Error?) -> Void) {
        lock.lock()
        attempts.append(request.identifier)
        pending[request.identifier] = request
        let gate = addGate
        addGate = nil
        lock.unlock()
        if let gate {
            gate.hold { [self] _ in settle(request, completion) }
        } else {
            settle(request, completion)
        }
    }

    private struct Refused: Error {}
    private func settle(_ request: UNNotificationRequest, _ completion: @escaping (Error?) -> Void) {
        lock.lock()
        pending.removeValue(forKey: request.identifier)
        let failed = rejected.contains(request.identifier)
        if !failed {
            if request.trigger == nil { delivered[request.identifier] = request }
            else { pending[request.identifier] = request }
        }
        lock.unlock()
        completion(failed ? Refused() : nil)
    }

    private func remove(_ ids: [String]) {
        lock.lock(); defer { lock.unlock() }
        removals.append(contentsOf: ids)
        for id in ids { pending.removeValue(forKey: id); delivered.removeValue(forKey: id) }
    }

    private func clear() {
        lock.lock(); defer { lock.unlock() }
        clears += 1
        nextClear?.fulfill()
        nextClear = nil
        pending.removeAll()
        delivered.removeAll()
    }
}

@MainActor
final class ReminderPollFixture {
    nonisolated static let meJson = #"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#
    static func note(_ id: String, read: Bool = false) -> NotificationOut {
        // Fixed fictional due instant; the feed has already decided this row is due.
        try! JSONDecoder().decode(NotificationOut.self, from: Data(
            #"{"id":"\#(id)","kind":"reminder","read":\#(read),"title":"Vitamin D","scheduled_for":"2026-10-19T12:00:00Z"}"#.utf8
        ))
    }

    let tokens: TokenStore
    let repo: DossierMDRepository
    private let actionRepo: DossierMDRepository
    let vault: OfflineVault
    let directory: URL
    let fake: ReminderPollDelivery
    let gate: Parked<Void>
    var publication: ReminderPublication { tokens.reminderPublication }
    var parked: XCTestExpectation { gate.entered }
    var session: Session
    var notes = [ReminderPollFixture.note("old-1"), ReminderPollFixture.note("old-2")]
    /// nil: the regimen read fails.
    var regimen: DoseRegimen?
    /// Runs while the regimen is being read, after the server answered.
    var duringRegimen: (() async throws -> Void)?
    var clock = Date() { didSet { let clock = clock; publication.clock = { clock } } }
    private(set) var feedFamilies: [String] = []
    private(set) var preferredFamilies: [String?] = []
    private var stage: PollStage?
    private var tasks: [Task<Void, Never>] = []
    private let hostRepository: DossierMDRepository?
    private let hostAuthRequested: Bool
    private var closed = false
    private var retainedRequest: UNNotificationRequest?
    private var queuedTaken: (() async -> Void)?
    private var queuedCompletion: XCTestExpectation?
    private var subscriptions = Set<AnyCancellable>()
    private var models: [MainViewModel] = []
    private(set) var takenCompletionCount = 0
    private var loginTask: Task<LoginOutcome, Error>?
    private var loginGate: Parked<Void>?

    init(stage: PollStage? = nil) {
        self.stage = stage
        hostRepository = Reminders.repository
        hostAuthRequested = Reminders.authRequested
        let gate = Parked<Void>("poll boundary parked")
        self.gate = gate
        let fake = ReminderPollDelivery(addGate: stage == .add ? gate : nil)
        self.fake = fake
        let tokens = TokenStore(reminderDelivery: fake.delivery)
        self.tokens = tokens
        tokens.clear()
        // Pin the stub server's keys and fix the OPAQUE client randomness for a later sign-in.
        try? OpaqueLoginStub.arm()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "sealed.refresh.token"))
        ReminderLifecycleURLProtocol.reset()
        let api = ApiService(tokens: tokens, session: ReminderLifecycleURLProtocol.session())
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        vault.write("user-1", "family-1", VaultDatasets.ME, Self.meJson)
        vault.write("user-1", "family-1", VaultDatasets.MEMBERS, "[]")
        vault.write("user-1", "family-1", VaultDatasets.FEATURE_FLAGS, "{}")
        // Construct the vaultless action client first: repository init installs token cleanup,
        // so the real lifecycle repository must remain its final owner.
        actionRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        session = Session(me: try! JSONDecoder().decode(Me.self, from: Data(Self.meJson.utf8)),
                          activeFamilyId: "family-1", selfMemberId: nil, flagResolution: .resolved)
        let identity = tokens.reminderIdentity()!
        // A save retains its completed retirement until explicit adoption.
        XCTAssertTrue(publication.bind(ReminderScope(userId: "user-1", familyId: "family-1"), identity: identity))
        Reminders.repository = repo
        Reminders.authRequested = true
    }

    var addAttempts: [String] { fake.addAttempts }
    var pendingIds: Set<String> { fake.pendingIds }
    var deliveredIds: Set<String> { fake.deliveredIds }

    var reads: ReminderPollReads {
        ReminderPollReads(
            authorize: { await self.pause(.authorization) },
            session: { await self.readSession($0) },
            widgets: { _ in await self.pause(.widgets) },
            feed: { await self.readFeed($0) },
            regimen: { _ in try await self.readRegimen() }
        )
    }

    private func pause(_ boundary: PollStage) async {
        guard stage == boundary else { return }
        stage = nil
        await gate.wait()
    }

    private func readSession(_ preferredFamilyId: String?) async -> Session {
        preferredFamilies.append(preferredFamilyId)
        await pause(.session)
        return session
    }

    private func readFeed(_ familyId: String) async -> [NotificationOut] {
        feedFamilies.append(familyId)
        await pause(.feed)
        return notes
    }

    private struct Unreadable: Error {}
    private func readRegimen() async throws -> DoseRegimen {
        guard let regimen else { throw Unreadable() }
        try await duringRegimen?()
        return regimen
    }

    func start() -> Task<Void, Never> {
        let reads = reads, clock = clock
        let work = Task { await Reminders.poll(repo, reads: reads, now: { clock }) }
        tasks.append(work)
        return work
    }

    func release() { gate.release(()) }

    func begin(_ exit: Exit) -> ReminderRetirement {
        let retirement = Reminders.beginTeardown(tokens)
        switch exit {
        case .signOut: tokens.clear()
        case .lock:
            try! tokens.enablePinLock(PinLock.seal("246810", Data("sealed.refresh.token".utf8)), PinLock.sealFillerDuress())
            tokens.clearMemory()
        case .familySwitch: break
        case .duress: tokens.clearMemory(sessionEnding: true)
        }
        return retirement
    }

    func adopt(userId: String, familyId: String) async {
        let target = ReminderScope(userId: userId, familyId: familyId)
        if let lease = publication.capture(), lease.scope != target { _ = Reminders.beginTeardown(tokens) }
        if let retirement = publication.currentRetirement { await Reminders.finishTeardown(retirement) }
        guard let identity = tokens.reminderIdentity() else { return XCTFail("adoption needs a usable session") }
        XCTAssertTrue(publication.bind(target, identity: identity))
        let me = try! JSONDecoder().decode(Me.self, from: Data(Self.meJson.replacingOccurrences(of: "user-1", with: userId).utf8))
        session = Session(me: me, activeFamilyId: familyId, selfMemberId: nil, flagResolution: .resolved)
    }

    func failAdd() { fake.reject(["old-1"]); release() }
    func neutralize() -> Task<Void, Never>? { Reminders.neutralizeExistingReminders() }
    var intakeRequests: [URLRequest] { ReminderLifecycleURLProtocol.requests.filter { $0.url?.path.hasSuffix("/supplements/s/log") == true } }
    var putBackAttempts: [String] { fake.addAttempts.filter { $0 == "taken-1" } }
    var cancellationAttempts: [String] { fake.cancellationAttempts }

    func retainTakenRequest(includeOwnerStamp: Bool = true) {
        let content = UNMutableNotificationContent()
        content.title = "Vitamin D"; content.body = "Ada"; content.sound = .default
        content.categoryIdentifier = Reminders.supplementCategoryId
        content.userInfo = ["family_id": "family-1", "supplement_id": "s", "route": "supplements"]
        if includeOwnerStamp { content.userInfo["mm_reminder_owner"] = publication.capture()?.requestOwnerStamp }
        retainedRequest = UNNotificationRequest(identifier: "taken-1", content: content, trigger: nil)
    }

    func queueTakenBeforeDispatch() {
        retainTakenRequest()
        let completed = XCTestExpectation(description: "queued Taken completion")
        queuedCompletion = completed
        let delegate = NotificationDelegate(dispatchTaken: { [self] work in queuedTaken = work })
        delegate.handleTakenTap(retainedRequest!, familyId: "family-1", supplementId: "s", repository: actionRepo) { [self] in
            Task { @MainActor in takenCompletionCount += 1; completed.fulfill() }
        }
    }

    func runQueuedTaken() async {
        let work = queuedTaken; queuedTaken = nil
        await work?()
        if let queuedCompletion {
            let result = await XCTWaiter.fulfillment(of: [queuedCompletion], timeout: 5)
            XCTAssertEqual(result, .completed)
        }
    }

    func dispatchRetainedTakenAndWait() async {
        await withCheckedContinuation { continuation in
            let delegate = NotificationDelegate()
            delegate.handleTakenTap(retainedRequest!, familyId: "family-1", supplementId: "s", repository: actionRepo) { [self] in
                // The handler is not MainActor isolated; keep the fixture counters there.
                Task { @MainActor in takenCompletionCount += 1; continuation.resume() }
            }
        }
    }

    var loginSessionReadParked: XCTestExpectation { loginGate!.entered }
    func startLoginWithParkedSessionRead() -> Task<LoginOutcome, Error> {
        let gate = Parked<Void>("new login session read")
        loginGate = gate
        ReminderLifecycleURLProtocol.park("/me", gate)
        ReminderLifecycleURLProtocol.reply("/me", body: Self.meJson.replacingOccurrences(of: "user-1", with: "user-2"))
        ReminderLifecycleURLProtocol.reply("/auth/opaque/login/finish", body: #"{"access_token":"other-access","refresh_token":"other-refresh","token_type":"bearer"}"#)
        let task = Task { try await repo.loginStubbed() }
        loginTask = task
        return task
    }
    func releaseLoginSessionRead() { loginGate?.release(()) }

    func viewModel() async -> MainViewModel {
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        models.append(vm)
        await loggedIn(vm)
        return vm
    }

    func loggedIn(_ vm: MainViewModel) async {
        let done = XCTestExpectation(description: "view model logged in")
        var observed = false
        vm.$auth.sink { state in
            if case .LoggedIn = state, !observed { observed = true; done.fulfill() }
        }.store(in: &subscriptions)
        let result = await XCTWaiter.fulfillment(of: [done], timeout: 10)
        XCTAssertEqual(result, .completed)
    }

    func loggedOut(_ vm: MainViewModel) async {
        let done = XCTestExpectation(description: "view model logged out")
        var observed = false
        vm.$auth.sink { state in
            if case .LoggedOut = state, !observed { observed = true; done.fulfill() }
        }.store(in: &subscriptions)
        let result = await XCTWaiter.fulfillment(of: [done], timeout: 10)
        XCTAssertEqual(result, .completed)
    }

    func enablePin(_ vm: MainViewModel, duress: String? = nil) async {
        vm.enablePinLock("246810", duress)
        let done = XCTestExpectation(description: "PIN lock armed")
        var observed = false
        vm.$pinLockEnabled.sink { enabled in
            if enabled && !observed { observed = true; done.fulfill() }
        }.store(in: &subscriptions)
        _ = await XCTWaiter.fulfillment(of: [done], timeout: 30)
        XCTAssertTrue(vm.pinLockEnabled)
    }

    func unlock(_ vm: MainViewModel, pin: String = "246810") async {
        vm.unlockWithPin(pin)
        let done = XCTestExpectation(description: "PIN classification/unlock finished")
        var observed = false
        vm.$unlocking.sink { busy in
            if !busy, !observed { observed = true; done.fulfill() }
        }.store(in: &subscriptions)
        let result = await XCTWaiter.fulfillment(of: [done], timeout: 30)
        XCTAssertEqual(result, .completed)
    }

    func close() async {
        guard !closed else { return }
        closed = true
        models.forEach { $0.onAppBackgrounded() }
        tokens.onSessionEnding = nil
        tokens.setSessionRejectionHandler(nil)
        tasks.forEach { $0.cancel() }
        release()
        fake.releaseGates()
        ReminderLifecycleURLProtocol.releaseGates()
        releaseLoginSessionRead()
        _ = try? await loginTask?.value
        for task in tasks { await task.value }
        repo.wipeOfflineVault()
        tokens.clear()
        OpaqueLoginStub.disarm()
        if let retirement = publication.currentRetirement { await retirement.finish() }
        try? FileManager.default.removeItem(at: directory)
        subscriptions.removeAll()
        models.removeAll()
        ReminderLifecycleURLProtocol.reset()
        Reminders.repository = hostRepository
        Reminders.authRequested = hostAuthRequested
    }
}

/// Callback-gated URLProtocol for actual login/logout/session/action paths. Gates never block a
/// URLSession thread. Cancellation suppresses delivery; cleanup always releases every gate.
final class ReminderLifecycleURLProtocol: URLProtocol {
    private static let lock = NSLock()
    private static var replies: [String: (Int, String)] = [:]
    private static var gates: [String: Parked<Void>] = [:]
    private static var seen: [URLRequest] = []
    private static var ownedGates: [Parked<Void>] = []
    private var stopped = false

    static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Self.self]
        return URLSession(configuration: config)
    }
    static var requests: [URLRequest] { lock.lock(); defer { lock.unlock() }; return seen }
    static func reset() {
        lock.lock()
        let held = ownedGates
        ownedGates = []
        gates = [:]; replies = [:]; seen = []
        lock.unlock()
        held.forEach { $0.release(()) }
    }
    static func park(_ suffix: String, _ gate: Parked<Void>) { lock.lock(); defer { lock.unlock() }; gates[suffix] = gate; ownedGates.append(gate) }
    static func releaseGates() {
        lock.lock()
        let held = ownedGates
        lock.unlock()
        held.forEach { $0.release(()) }
    }
    static func reply(_ suffix: String, status: Int = 200, body: String) {
        lock.lock(); defer { lock.unlock() }; replies[suffix] = (status, body)
    }
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        Self.lock.lock()
        Self.seen.append(request)
        let path = request.url!.path
        Diag.log("req \(path)")
        let reply = Self.replies.first { path.hasSuffix($0.key) }?.value ?? Self.defaultReply(path)
        let gateKey = Self.gates.keys.first { path.hasSuffix($0) }
        let gate = gateKey.flatMap { Self.gates.removeValue(forKey: $0) }
        Self.lock.unlock()
        let finish = { [self] in
            Self.lock.lock()
            let cancelled = stopped
            Self.lock.unlock()
            guard !cancelled else { return }
            let response = HTTPURLResponse(url: request.url!, statusCode: reply.0, httpVersion: "HTTP/1.1",
                                           headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(reply.1.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
        if let gate { gate.hold { _ in finish() } } else { finish() }
    }
    override func stopLoading() { Diag.log("stop \(request.url!.path)"); Self.lock.lock(); stopped = true; Self.lock.unlock() }
    private static func defaultReply(_ path: String) -> (Int, String) {
        if path.hasSuffix("/me") { return (200, ReminderPollFixture.meJson) }
        // The sign-in the app performs (OpaqueLoginStub); a test scripts `/finish` with its tokens.
        if path.hasSuffix("/auth/vault-epoch") { return (200, OpaqueLoginStub.vaultEpochBody) }
        if path.hasSuffix("/auth/opaque/login/start") { return (200, OpaqueLoginStub.loginStartBody) }
        if path.hasSuffix("/auth/vault-keys") { return (200, OpaqueLoginStub.vaultKeysBody) }
        if path.hasSuffix("/auth/refresh") { return (200, #"{"access_token":"access","refresh_token":"sealed.refresh.token","token_type":"bearer"}"#) }
        if path.hasSuffix("/supplements/s/log") { return (404, #"{"detail":"not found"}"#) }
        if path.hasSuffix("/members") || path.hasSuffix("/notifications") { return (200, "[]") }
        return (200, "{}")
    }
}

/// TEMPORARY diagnosis.
enum Diag {
    private static let lock = NSLock()
    private static var lines: [String] = []
    private static var start = Date()
    static func reset() { lock.lock(); lines = []; start = Date(); lock.unlock() }
    static func log(_ text: String) {
        lock.lock(); lines.append(String(format: "%.2f ", Date().timeIntervalSince(start)) + text); lock.unlock()
    }
    static var text: String { lock.lock(); defer { lock.unlock() }; return "DIAG " + lines.joined(separator: " | ") }
}
