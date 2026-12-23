import SwiftUI

// TWIN: Android ui/PendingCaptures.kt.
let CAPTURE_RECEIPT = "Saved — will sync"
// TWIN: Android MEASUREMENT_CAPTURE_RECEIPT.
let MEASUREMENT_CAPTURE_RECEIPT = "Saved on this device — waiting to sync."
// TWIN: Android OfflineState.kt OFFLINE_RECEIPT — the in-place receipt for a quick log saved offline.
let OFFLINE_RECEIPT = "Saved on this device — it will send when you're back online."
func captureReceipt(_ outcome: QuickLogOutcome?) -> String? {
    switch outcome {
    case .CAPTURED: return CAPTURE_RECEIPT
    case .SAVED_OFFLINE: return OFFLINE_RECEIPT
    default: return nil
    }
}

/// TWIN: Android PendingCaptures.kt `FOOD_WAITING`.
let FOOD_WAITING = "Food waiting to sync isn't included here yet."

/// Whether a food or saved-meal capture that DossierMD has not refused is for a day in `days`.
func foodCaptured(_ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String,
                  _ days: ClosedRange<String>, kinds: Set<String> = ["food_entry", "meal_preset_log"]) -> Bool {
    writes.contains { write in
        guard write.familyId == familyId, kinds.contains(write.kind), write.failureStatus == nil,
              let body = try? JSONSerialization.jsonObject(with: Data(write.bodyJson.utf8)) as? [String: Any],
              body["member_id"] as? String == memberId, let day = body["logged_on"] as? String else { return false }
        return days.contains(day)
    }
}

/// Whether `read` leaves out food or a saved meal captured for a day in `days`. TWIN: Android foodWaiting.
func foodWaiting(_ writes: [OfflineQueue.PendingWrite], _ familyId: String, _ memberId: String, _ days: ClosedRange<String>,
                 _ read: FoodHistoryRead?) -> Bool {
    foodCaptured(writes.filter { ($0.willReplay || $0.confirmedId != nil) && $0.isMissing(from: read) }, familyId, memberId, days)
}

extension View {
    /// Reads the food diary again once DossierMD has confirmed waiting food. TWIN: Android OnCaptureConfirmed.
    func onFoodConfirmed(_ captures: PendingCaptures, _ reload: @escaping () -> Void) -> some View {
        onChange(of: Set(captures.writes.filter { ["food_entry", "meal_preset_log"].contains($0.kind) }.compactMap(\.confirmedId))) { before, now in
            if !now.isSubset(of: before) { reload() }
        }
    }
}

struct CaptureRefusalNotice: View {
    let writes: [OfflineQueue.PendingWrite]
    let familyId: String
    let kinds: Set<String>
    var body: some View {
        let refused = writes.filter { $0.familyId == familyId && kinds.contains($0.kind) && $0.failureStatus != nil }
        if !refused.isEmpty {
            MutedText("\(refused.count) saved \(refused.count == 1 ? "entry needs" : "entries need") review; DossierMD refused to sync (\(Set(refused.compactMap(\.failureStatus)).sorted().map(String.init).joined(separator: ", "))).")
        }
    }
}

// TWIN: Android ParkedCaptureNotice. Review acknowledges the warning, never the capture; only a
// confirmed Discard removes an entry.
struct ParkedCaptureNotice: View {
    let queue: OfflineQueue?
    let writes: [OfflineQueue.PendingWrite]
    let familyId: String
    @State private var reviewed = false
    @State private var discarding: OfflineQueue.PendingWrite?
    @State private var discardError: String?
    private func noun(_ write: OfflineQueue.PendingWrite) -> String { write.kind.replacingOccurrences(of: "_", with: " ") }
    var body: some View {
        let parked = writes.filter { $0.familyId == familyId && $0.confirmedId == nil && $0.retryBlockedReason != nil }
        if !parked.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                FormActionMessage(error: "This attempt is too old to retry safely. Check your saved history before starting a new entry.")
                DisclosureGroup("\(parked.count) saved \(parked.count == 1 ? "entry needs" : "entries need") history review") {
                    // Bounded like CaptureFeedback: a long list must leave the page below reachable.
                    ScrollView { VStack(alignment: .leading, spacing: 8) { ForEach(parked, id: \.idempotencyKey) { write in
                        let date = write.retryBlockedReason == "clock" ? "Capture time unavailable" : fmtInstant(write.capturedAtEpochMs)
                        let label = "\(noun(write).capitalized) · \(date)"
                        MutedText(label)
                        if queue != nil {
                            Button("Discard", role: .destructive) { discarding = write }
                                .frame(minHeight: 44).accessibilityLabel("Discard \(label)")
                        }
                    } } }.frame(maxHeight: 240)
                }.frame(minHeight: 44)
                if let discardError { WriteErrorText(message: discardError) }
                if reviewed { MutedText("Starting a new entry could create a duplicate if the earlier save completed.") }
                else { Button("I've checked saved history") { reviewed = true }.frame(minHeight: 44) }
            }
            .onChange(of: parked.map(\.idempotencyKey).sorted()) { _, _ in reviewed = false; discardError = nil }
            .confirmationDialog("Discard this \(discarding.map(noun) ?? "entry")?", isPresented: Binding(
                get: { discarding != nil }, set: { if !$0 { discarding = nil } }), titleVisibility: .visible, presenting: discarding) { write in
                Button("Discard", role: .destructive) { discard(write) }
                Button("Cancel", role: .cancel) {}
            } message: { _ in Text("This removes the copy on this device. It may already be in your saved history.") }
        }
    }
    private func discard(_ write: OfflineQueue.PendingWrite) {
        guard let queue else { return }
        Task {
            do { try await Task.detached { try await queue.remove(write.idempotencyKey) }.value }
            catch { discardError = "Could not discard this \(noun(write)). Please try again." }
        }
    }
}

struct CaptureRead {
    let writes: [OfflineQueue.PendingWrite]
    let ready: Bool
}
// TWIN: Android captureRead: unopened capture inventory remains unknown.
func captureRead(_ queue: OfflineQueue?, _ observed: [OfflineQueue.PendingWrite]?) -> CaptureRead {
    let current = queue?.openedProjection() ?? observed
    return CaptureRead(writes: current ?? [], ready: queue == nil || current != nil)
}

// TWIN: Android ui/PendingCaptures.kt. Disk/crypto never runs on the UI thread.
@MainActor final class PendingCaptures: ObservableObject {
    @Published private(set) var writes: [OfflineQueue.PendingWrite] = []
    private var requestVersion = 0
    private var owner: OfflineQueue?
    var confirmations: Set<String> { Set(writes.compactMap { write in write.confirmedId.map { "\(write.idempotencyKey)|\($0)" } }) }
    func current(_ repo: DossierMDRepository) -> CaptureRead {
        let queue = repo.offlineQueue()
        return captureRead(queue, nil)
    }
    func refresh(_ repo: DossierMDRepository, snapshot: @escaping @Sendable (OfflineQueue) async -> [OfflineQueue.PendingWrite] = { await $0.projectionSnapshot() }) async {
        requestVersion += 1
        let version = requestVersion
        guard let queue = repo.offlineQueue() else { writes = []; owner = nil; return }
        if owner !== queue { owner = queue; writes = [] }
        let rows = await Task.detached { await snapshot(queue) }.value
        guard repo.offlineQueue() === queue, owner === queue, version == requestVersion else { return }
        writes = rows
    }
}

extension View {
    func observeCaptures(_ repo: DossierMDRepository, _ captures: PendingCaptures, _ identity: String) -> some View {
        task(id: identity) { await captures.refresh(repo) }
            .onReceive(NotificationCenter.default.publisher(for: OfflineQueue.didChange)) { _ in
                Task { await captures.refresh(repo) }
            }
    }
}


// TWIN: Android RefusedCaptureReceipt; persistent, named and accessible with explicit actions.
struct RefusedCaptureReceipt: View {
    let repo: DossierMDRepository
    let write: OfflineQueue.PendingWrite
    let title: String
    let noun: String
    var reviewLabel: String? = nil
    var onReview: (() -> Void)? = nil
    @State private var discard = false
    @State private var actionError: String?
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title).accessibilityAddTraits(.updatesFrequently)
            MutedText(write.failureBody.flatMap { serverDetail($0) }
                ?? "DossierMD refused to save this \(noun). Your copy is still on this device.")
            if let reviewLabel, let onReview { Button(reviewLabel, action: onReview) }
            HStack {
                // TWIN: Android RefusedEntryActions. Measurement Retry lives in the shell.
                // A journal save refused for a changed day would be refused again: the journal asks which to keep.
                if write.kind != "measurement" && !isJournalConflict(write) {
                    Button("Retry sync") { change { queue in
                        guard let current = await queue.snapshot().first(where: { $0.idempotencyKey == write.idempotencyKey }), current.retryBlockedReason == nil else { return }
                        try await queue.setFailure(write.idempotencyKey, nil)
                        if try await queue.prepareForSend(write.idempotencyKey, queue.retryClock.wallMs()) != nil { OfflineReplay.schedule(userRetry: true) }
                    } }.disabled(repo.offlineQueue()?.openedProjection()?.first(where: { $0.idempotencyKey == write.idempotencyKey }).map { $0.retryBlockedReason != nil || $0.confirmedId != nil } ?? true)
                }
                Button("Discard", role: .destructive) { discard = true }
            }
            if let actionError { WriteErrorText(message: actionError) }
        }
        .confirmationDialog("Discard this \(noun)?", isPresented: $discard, titleVisibility: .visible) {
            Button("Discard", role: .destructive) { change { try await $0.remove(write.idempotencyKey) } }
            Button("Cancel", role: .cancel) {}
        } message: { Text("This removes the copy on this device. It may already be in your saved history.") }
    }
    private func change(_ operation: @escaping @Sendable (OfflineQueue) async throws -> Void) {
        guard let queue = repo.offlineQueue() else { return }
        Task {
            do { try await Task.detached { try await operation(queue) }.value }
            catch { actionError = "Could not update this \(noun). Please try again." }
        }
    }
}

// TWIN: Android queued-domain rows and RefusedCaptureReceipt.
struct CaptureFeedback: View {
    let repo: DossierMDRepository
    let writes: [OfflineQueue.PendingWrite]
    let familyId: String
    let memberId: String?
    let kinds: Set<String>
    var includeConfirmed: Bool = false
    var members: [MemberDto] = []
    private var visible: [OfflineQueue.PendingWrite] {
        writes.filter { write in
            guard write.familyId == familyId, kinds.contains(write.kind), (includeConfirmed || write.confirmedId == nil),
                  let object = try? JSONSerialization.jsonObject(with: Data(write.bodyJson.utf8)) as? [String: Any] else { return false }
            if write.kind == "measurement" && write.confirmedId != nil && repo.offlineQueue()?.awaitingHistory(write.idempotencyKey) != true { return false }
            return memberId == nil || object["member_id"] as? String == memberId
        }
    }
    var body: some View {
        if kinds == ["measurement"] {
            if !visible.isEmpty {
                // TWIN: Android CaptureFeedback; keep the route reachable with long notes/backlogs.
                ScrollView { VStack(alignment: .leading, spacing: 8) { entries } }.frame(maxHeight: 240)
                    .accessibilityIdentifier("measurement-capture-feedback")
            }
        } else { entries }
    }
    private var entries: some View {
        ForEach(visible, id: \.idempotencyKey) { write in
            if write.kind == "measurement" {
                if write.confirmedId == nil || repo.offlineQueue()?.awaitingHistory(write.idempotencyKey) == true {
                    MeasurementCaptureReceipt(repo: repo, write: write, members: members)
                }
            } else {
            let noun = write.kind == "stand_test" ? "Stand test" : write.kind == "checkin" ? "Check-in" : write.kind == "episode" ? "Episode" : write.kind == "cycle_log" ? "Cycle day" : write.kind == "newborn_log" ? "Care log" : "Journal entry"
            if write.retryBlockedReason != nil {
                MutedText("\(noun) · Check your saved history")
            } else if write.failureStatus != nil {
                RefusedCaptureReceipt(repo: repo, write: write, title: "\(noun) refused", noun: "entry")
            } else {
                Text("\(noun) · \(write.confirmedId == nil ? CAPTURE_RECEIPT : "Saved")").accessibilityAddTraits(.updatesFrequently)
            }
            }
        }
    }
}

// TWIN: Android CaptureFeedback. One keyed shell receipt; never rebuild a POST from displayed values.
private struct MeasurementCaptureReceipt: View {
    let repo: DossierMDRepository
    let write: OfflineQueue.PendingWrite
    let members: [MemberDto]
    @State private var busy = false
    @State private var actionError: String?
    @State private var reviewed = false
    private var canRetry: Bool {
        write.confirmedId == nil && write.retryBlockedReason == nil && ![401, 403, 404, 409].contains(write.failureStatus ?? 0)
    }
    private var refusal: String? {
        if write.retryBlockedReason != nil { return nil }
        if [404, 409].contains(write.failureStatus ?? 0) { return KEYED_WRITE_SPENT }
        if write.failureStatus != nil {
            return write.failureBody.flatMap(serverDetail) ?? "DossierMD refused to save this reading. Your copy is still on this device."
        }
        return nil
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let body = try? JSONDecoder().decode(MeasurementCreate.self, from: Data(write.bodyJson.utf8)) {
                let person = members.first { $0.id == body.member_id }?.display_name ?? "Original person"
                MutedText("\(person) · \(prettyMetric(body.metric_type, body.custom_metric))")
                // Twin: Android ui/PendingCaptures.kt. A unitless reading or one without a time drops that
                // part instead of leaving a stray space or a trailing " · ".
                let reading = ["\(body.value)\(body.value2.map { " / \($0)" } ?? "")", body.unit.flatMap { $0.isEmpty ? nil : $0 }]
                    .compactMap { $0 }.joined(separator: " ")
                MutedText([reading, body.measured_at.map { fmtDateTime($0) }].compactMap { $0 }.joined(separator: " · "))
                if let notes = body.notes { MutedText(notes) }
            }
            if write.failureStatus != nil { Text("Needs review") }
            if write.retryBlockedReason != nil { MutedText("Reading · Check your saved history") }
            else if refusal == nil && actionError == nil {
                Text(write.confirmedId == nil ? MEASUREMENT_CAPTURE_RECEIPT : "Saved").accessibilityAddTraits(.updatesFrequently)
            }
            FormActionMessage(error: actionError ?? refusal, onRetry: canRetry ? retry : nil,
                retryEnabled: !busy, retryLabel: "Retry sync")
            if write.retryBlockedReason == nil && [404, 409].contains(write.failureStatus ?? 0) {
                if reviewed { MutedText("Starting a new entry could create a duplicate if the earlier save completed.") }
                else { Button("I've checked saved history") { reviewed = true }.frame(minHeight: 44) }
            }
        }
    }
    private func retry() {
        guard !busy, canRetry, let queue = repo.offlineQueue() else { return }
        let generation = repo.tokens.refreshOwner()?.generation
        busy = true
        Task { @MainActor in
            defer { busy = false }
            do {
                let ready = try await Task.detached {
                    guard repo.offlineQueue() === queue, repo.tokens.refreshOwner()?.generation == generation,
                          let live = await queue.snapshot().first(where: { $0.idempotencyKey == write.idempotencyKey }),
                          live.retryBlockedReason == nil, ![401, 403, 404, 409].contains(live.failureStatus ?? 0) else { return false }
                    if live.failureStatus != nil { try await queue.setFailure(live.idempotencyKey, nil) }
                    return try await queue.prepareForSend(live.idempotencyKey, queue.retryClock.wallMs()) != nil
                }.value
                guard ready, repo.offlineQueue() === queue, repo.tokens.refreshOwner()?.generation == generation else { return }
                OfflineState.shared.retry(); OfflineReplay.schedule(userRetry: true)
            } catch {
                if repo.offlineQueue() === queue && repo.tokens.refreshOwner()?.generation == generation {
                    actionError = "Could not retry this reading. Please try again."
                }
            }
        }
    }
}

// TWIN: Android CaptureReceipt; status follows one immutable capture key.
struct CaptureReceipt {
    let key: String
    let outcome: QuickLogOutcome
    func text(_ writes: [OfflineQueue.PendingWrite]) -> String? {
        let write = writes.first { $0.idempotencyKey == key }
        if write == nil && outcome != .SYNCED { return nil }
        if write?.failureStatus != nil || write?.retryBlockedReason != nil { return nil }
        if write?.confirmedId != nil { return "Saved" }
        return captureReceipt(outcome) ?? "Saved"
    }
}
func captureWithReceipt(_ write: () async throws -> QuickLogOutcome) async throws -> CaptureReceipt {
    // Inside the canonical keyed runner the attempt's own identity (key, frozen bytes, owner)
    // already travels in the task; a fresh key here would turn Retry into a second entry.
    // TWIN: Android captureWithReceipt.
    if let attempt = CaptureIdentity.idempotencyKey { return CaptureReceipt(key: attempt, outcome: try await write()) }
    let key = UUID().uuidString
    return try await CaptureIdentity.$idempotencyKey.withValue(key) {
        CaptureReceipt(key: key, outcome: try await write())
    }
}

struct RefusedIntakeReceipts: View {
    let repo: DossierMDRepository
    let writes: [OfflineQueue.PendingWrite]
    let regimens: [SupplementOut]
    let familyId: String
    let memberId: String?
    var body: some View {
        ForEach(writes.filter { write in
            write.familyId == familyId && write.kind == "supplement_intake" && write.failureStatus != nil &&
            regimens.contains { (memberId == nil || $0.member_id == memberId) && write.pathSuffix == "supplements/\($0.id)/log" }
        }, id: \.idempotencyKey) { write in
            let name = regimens.first { write.pathSuffix == "supplements/\($0.id)/log" }?.name ?? "Dose"
            RefusedCaptureReceipt(repo: repo, write: write, title: "Dose refused: \(name)", noun: "dose")
        }
    }
}

// TWIN: Android recaptureReviewed. Unchanged retry keeps its key; a corrected payload gets a
// new capture before the refused copy is removed. An enqueue failure never loses the draft.
func recaptureReviewed<B: Encodable>(_ repo: DossierMDRepository, _ previous: OfflineQueue.PendingWrite?,
    _ body: B, sourceDocumentId: String? = nil, _ write: (_ idempotencyKey: String) async throws -> QuickLogOutcome) async throws -> CaptureReceipt {
    let queue = repo.offlineQueue()
    let bodyJson = try captureBodyJson(body)
    let unchanged = previous.map { $0.bodyJson.utf8.elementsEqual(bodyJson.utf8) } ?? false
    let key = unchanged ? previous!.idempotencyKey : UUID().uuidString
    func dropRefused() async throws {
        guard let previous, let queue, repo.offlineQueue() === queue else { return }
        if previous.idempotencyKey != key {
            try await Task.detached { try await queue.remove(previous.idempotencyKey) }.value
        }
        repo.scheduleUserRetry()
    }
    let receipt: CaptureReceipt
    do {
        receipt = try await CaptureIdentity.$sourceDocumentId.withValue(sourceDocumentId ?? previous?.sourceDocumentId) {
            try await CaptureIdentity.$idempotencyKey.withValue(key) {
                CaptureReceipt(key: key, outcome: try await write(key))
            }
        }
    } catch {
        // TWIN: Android recaptureReviewed. The corrected copy may already be queued when the write
        // throws afterwards; leaving the refused one beside it would replay the entry twice.
        if key != previous?.idempotencyKey, let queue {
            let queued = await queue.snapshot().contains { $0.idempotencyKey == key }
            if queued { try? await dropRefused() }
        }
        throw error
    }
    try await dropRefused()
    return receipt
}

/// Canonical-form twin of ``recaptureReviewed``: the keyed runner's CaptureIdentity already carries
/// this NEW intent's key and frozen bytes, so nothing is re-keyed here. Once the replacement is
/// durably captured (or a write after capture throws), the reviewed, refused original is removed.
/// TWIN: Android replaceReviewed.
func replaceReviewed(_ repo: DossierMDRepository, _ refused: OfflineQueue.PendingWrite?,
    _ write: () async throws -> QuickLogOutcome) async throws -> QuickLogOutcome {
    let key = CaptureIdentity.idempotencyKey
    let queue = repo.offlineQueue()
    func dropRefused() async throws {
        guard let refused, let queue, repo.offlineQueue() === queue else { return }
        if refused.idempotencyKey != key {
            try await Task.detached { try await queue.remove(refused.idempotencyKey) }.value
        }
        repo.scheduleUserRetry()
    }
    let outcome: QuickLogOutcome
    do { outcome = try await write() } catch {
        if refused != nil, let key, let queue, await queue.snapshot().contains(where: { $0.idempotencyKey == key }) {
            try? await dropRefused()
        }
        throw error
    }
    try await dropRefused()
    return outcome
}
