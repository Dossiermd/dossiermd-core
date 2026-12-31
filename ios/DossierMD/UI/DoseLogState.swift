import SwiftUI

// TWIN: Android UNDO_FAILED.
let UNDO_FAILED = "Could not undo this dose. It may still be saved."

// TWIN: Android ui/DoseChecklist.kt and ui/design/UndoTransaction.kt.
@MainActor final class DoseLogState: ObservableObject {
    static let shared = DoseLogState()
    @Published private(set) var provisional: [OfflineQueue.PendingWrite] = []
    @Published private(set) var message: String?
    @Published private(set) var blockedIds: Set<String> = []
    /// Committed doses whose answer was lost (or which could not be captured): each is ONE frozen
    /// keyed attempt — the Undo echo's key and bytes — so Retry resends exactly it, and its regimen
    /// stays guarded meanwhile. TWIN: Android DoseLogState.held.
    @Published private(set) var held: [HeldDose] = []
    private var owner: String?
    /// How many doses were settled so far: a read that began at the current number has them all.
    private(set) var settledWrites = 0
    private struct SettledDose { let version: Int; let memberId: String? }
    private var settled: [String: SettledDose] = [:]
    private var blockedKeys: [String: String] = [:]
    private var undoKeys: Set<String> = []
    private var timer: Task<Void, Never>?
    private var commit: (() -> Void)?
    /// Takes the armed dose off the disk again on Undo.
    private var discard: (() -> Void)?

    struct HeldDose: Identifiable {
        var id: String { snapshot.key }
        let regimenId: String
        let name: String
        let memberId: String?
        let snapshot: WriteSnapshot
        var submit: CreateSubmit
        let send: (WriteSnapshot) async -> FormWriteResult
    }

    func configure(_ user: String, _ family: String) {
        let next = "\(user)|\(family)"
        if owner != next { reset(); owner = next }
    }
    func reset() {
        timer?.cancel(); timer = nil; commit = nil; discard = nil; undoKeys = []
        provisional = []; message = nil; blockedIds = []; owner = nil; settled = [:]; settledWrites = 0; blockedKeys = [:]
        held = []
    }
    func undo() {
        timer?.cancel(); timer = nil; commit = nil
        discard?(); discard = nil
        let ids = provisional.filter { undoKeys.contains($0.idempotencyKey) }.map { String($0.pathSuffix.split(separator: "/")[1]) }
        provisional.removeAll { undoKeys.contains($0.idempotencyKey) }
        blockedIds.subtract(ids)
        for id in ids { blockedKeys.removeValue(forKey: id); settled.removeValue(forKey: id) }
        undoKeys = []; message = nil
    }
    func flush() {
        timer?.cancel(); timer = nil
        let action = commit; commit = nil; discard = nil; undoKeys = []; message = nil
        action?()
    }
    /// One dose of [regimen]: a checklist tick (its moment) or the quick-add sheet's own [body].
    /// The committed dose is one frozen keyed attempt through the canonical runner: the Undo echo's
    /// key is the queue key, and Retry resends these exact bytes. TWIN: Android MainViewModel.doseLogFor.
    func deferDose(_ repo: DossierMDRepository, _ user: String, _ family: String, _ regimen: SupplementOut, _ captured: String,
        body: SupplementIntakeCreate? = nil, joining: Bool = false) {
        configure(user, family)
        guard free(regimen.id, joining) else { return }
        let key = UUID().uuidString
        let intake = body ?? SupplementIntakeCreate(taken_at: captured)
        guard let bodyJson = try? captureBodyJson(intake) else { return }
        let entry = OfflineQueue.PendingWrite(idempotencyKey: key, kind: "supplement_intake", familyId: family,
            pathSuffix: "supplements/\(regimen.id)/log", bodyJson: bodyJson,
            capturedAtEpochMs: RetryClock.system.wallMs())
        let writeOwner = formWriteOwner(repo, family, regimen.member_id, entry.pathSuffix)
        deferCapture(entry, regimenId: regimen.id, name: regimen.name, memberId: regimen.member_id, owner: writeOwner,
            onTick: { await repo.holdTicked([entry], generation: writeOwner.epoch) },
            onUndo: { await repo.undoTicked([entry.idempotencyKey]) },
            onRelease: { repo.releaseTicked([entry.idempotencyKey]) }, joining: joining,
            skipped: intake.status == "skipped") { frozen in
            await runFormWrite(snapshot: frozen) { snapshot in
                try await repo.logSupplementIntake(snapshot.owner.familyId, regimen.id,
                    try snapshot.decoded(SupplementIntakeCreate.self), idempotencyKey: snapshot.key)
            }
        }
    }

    /// Whether a dose of [regimenId] may be armed: not while another waits to be saved, except one that
    /// joins the same undo window.
    private func free(_ regimenId: String, _ joining: Bool) -> Bool {
        !blockedIds.contains(regimenId) || (joining && blockedKeys[regimenId].map(undoKeys.contains) == true)
    }

    // The same provisional transaction is used by every checklist; nothing is sent until Undo closes.
    // [onTick] puts the dose on disk meanwhile, held back, so the app closing cannot lose it (true
    // once it is there), and [onUndo] takes it off again. [onRelease] leaves a stored dose whose own send
    // never took it to the queue (true when the queue sends it). TWIN: Android DoseLogState's.
    // [send] is the dose's keyed sender (deferDose's runFormWrite); [owner] the attempt's owner.
    // [joining] adds the dose to the open undo window, so that one Undo takes back all of them.
    func deferCapture(_ entry: OfflineQueue.PendingWrite, regimenId: String, name: String, memberId: String? = nil,
        owner writeOwner: WriteOwner? = nil, onTick: (() async -> Bool)? = nil, onUndo: (() async -> Void)? = nil,
        onRelease: (() -> Bool)? = nil, joining: Bool = false, skipped: Bool = false, send: @escaping (WriteSnapshot) async -> FormWriteResult) {
        guard free(regimenId, joining) else { return }
        if !joining { flush() }
        let key = entry.idempotencyKey
        provisional.append(entry); blockedIds.insert(regimenId); blockedKeys[regimenId] = key
        settled.removeValue(forKey: regimenId); undoKeys.insert(key)
        message = undoKeys.count == 1 ? "\(name) \(skipped ? "skipped" : "marked taken")" : "\(undoKeys.count) doses marked taken"
        let capturedOwner = owner
        // Frozen at the tick: the body is the echo's own bytes, the capture moment is now.
        let snapshot = WriteSnapshot(
            owner: writeOwner ?? WriteOwner(epoch: nil, userId: "", familyId: entry.familyId, subjectId: memberId ?? "", endpoint: entry.pathSuffix),
            bodyJson: entry.bodyJson, key: key, capturedAtEpochMs: RetryClock.system.wallMs())
        let ticked = onTick.map { save in Task { @MainActor in await save() } }
        let joinedDiscard = discard, joinedCommit = commit
        discard = {
            joinedDiscard?()
            Task { @MainActor in if await ticked?.value == true { await onUndo?() } }
        }
        commit = { [weak self] in
            joinedCommit?()
            Task { @MainActor in
                // The tick's own save first, so it can never come after this one and hold a dose already sent.
                _ = await ticked?.value
                var submit = CreateSubmit()
                guard let frozen = submit.begin(snapshot: snapshot) else { return }
                var result = await send(frozen)
                // The queue sends the stored dose, so there is nothing to retry here.
                if result.outcome == nil, onRelease?() == true { result = FormWriteResult(outcome: .CAPTURED, error: nil) }
                submit.end(outcome: result.outcome, error: result.error)
                self?.settleSend(HeldDose(regimenId: regimenId, name: name, memberId: memberId, snapshot: frozen, submit: submit, send: send),
                    result, capturedOwner)
            }
        }
        timer?.cancel()
        timer = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            guard !Task.isCancelled else { return }
            self?.flush()
        }
    }

    /// Where one send of a committed dose leaves it: settled on a receipt; released and reported
    /// on a definite refusal (nothing was filed); otherwise held for Retry with its regimen guarded.
    private func settleSend(_ dose: HeldDose, _ result: FormWriteResult, _ capturedOwner: String?) {
        guard owner == capturedOwner else { return }
        let regimenId = dose.regimenId, key = dose.snapshot.key
        if result.outcome != nil {
            held.removeAll { $0.id == key }
            guard blockedKeys[regimenId] == key else { return }
            settledWrites += 1
            settled[regimenId] = SettledDose(version: settledWrites, memberId: dose.memberId)
            SupplementsRefresh.shared.bump()
            return
        }
        provisional.removeAll { $0.idempotencyKey == key }
        if let error = result.error, Self.definiteRefusal(error) {
            held.removeAll { $0.id == key }
            if blockedKeys[regimenId] == key { blockedIds.remove(regimenId); blockedKeys.removeValue(forKey: regimenId) }
            OfflineState.shared.toast = friendlyWriteError(error, "Couldn't save this dose.")
            return
        }
        if let index = held.firstIndex(where: { $0.id == key }) { held[index] = dose } else { held.append(dose) }
        blockedIds.insert(regimenId); blockedKeys[regimenId] = key
    }

    /// A server refusal before anything was filed (a 4xx other than a spent key). A lost answer,
    /// a 5xx, a capture failure on this device or a known-offline refusal is never one.
    /// An appliance's non-JSON 401/403 is unreachable, never a refusal (TWIN: Android DoseLogState.ended).
    static func definiteRefusal(_ error: Error) -> Bool {
        guard let api = error as? ApiError, !OfflinePolicy.isUnreachable(error) else { return false }
        return api.status < 500 && api.status != 404 && api.status != 409
    }

    /// Retry of a held dose: the same frozen key and bytes, through its own keyed sender.
    func retryHeld(_ key: String) {
        guard let index = held.firstIndex(where: { $0.id == key }), held[index].submit.canReplay else { return }
        var dose = held[index]
        let begun = dose.submit.begin(snapshot: dose.snapshot)
        held[index] = dose
        guard let frozen = begun else { return }
        let capturedOwner = owner, send = dose.send
        Task { @MainActor in
            let result = await send(frozen)
            guard self.owner == capturedOwner, let i = self.held.firstIndex(where: { $0.id == key }) else { return }
            self.held[i].submit.end(outcome: result.outcome, error: result.error)
            self.settleSend(self.held[i], result, capturedOwner)
        }
    }

    /// "Start a new entry" after review: the held dose may have been written, so its regimen stays
    /// guarded until a read that begins after this answers.
    func startNewAfterReview(_ key: String) {
        guard let index = held.firstIndex(where: { $0.id == key }) else { return }
        held[index].submit.startNewAfterReview()
        guard held[index].submit.snapshot == nil else { return }
        let dose = held.remove(at: index)
        settledWrites += 1
        settled[dose.regimenId] = SettledDose(version: settledWrites, memberId: dose.memberId)
    }

    /// Every held dose of [memberId]'s view (nil: everyone) — the canonical recovery line for a
    /// committed dose whose answer was lost: its copy, Retry (the same key and bytes) and, once
    /// spent, "Start a new entry". TWIN: Android DoseLogState.RetainedDoses.
    struct HeldDoses: View {
        @ObservedObject var state: DoseLogState
        var memberId: String? = nil
        var body: some View {
            ForEach(state.held.filter { memberId == nil || $0.memberId == memberId }) { dose in
                VStack(alignment: .leading, spacing: 4) {
                    Text(dose.name).font(.subheadline.weight(.semibold))
                    FormActionMessage(error: dose.submit.error,
                        onRetry: dose.submit.canReplay ? { state.retryHeld(dose.id) } : nil,
                        retryEnabled: !dose.submit.saving, failureRevision: dose.submit.failureRevision,
                        onStartNewAfterReview: dose.submit.phase == .PARKED ? { state.startNewAfterReview(dose.id) } : nil)
                }
            }
        }
    }

    // TWIN: Android DoseLogState.readIntakes. An offline capture must not block a second
    // scheduled/as-needed dose forever; a read begun after capture releases its guard.
    func readIntakes<T>(memberId: String? = nil, _ read: () async throws -> T) async throws -> T {
        let begun = settledWrites
        let capturedOwner = owner
        func landed() {
            guard owner == capturedOwner else { return }
            let ids = Array(settled.filter { $0.value.version <= begun && (memberId == nil || $0.value.memberId == memberId) }.keys)
            blockedIds.subtract(ids)
            for id in ids { settled.removeValue(forKey: id); blockedKeys.removeValue(forKey: id) }
        }
        do { let result = try await read(); landed(); return result }
        catch { if !(error is CancellationError) { landed() }; throw error }
    }

    func handoff(_ writes: [OfflineQueue.PendingWrite], _ saved: Set<String>) {
        let keys = Set(writes.map(\.idempotencyKey))
        provisional.removeAll { keys.contains($0.idempotencyKey) }
        for write in writes where write.kind == "supplement_intake" {
            let parts = write.pathSuffix.split(separator: "/")
            if parts.count == 3, blockedKeys[String(parts[1])] == write.idempotencyKey,
               write.failureStatus != nil || saved.contains(write.confirmedId ?? "") {
                let id = String(parts[1])
                blockedIds.remove(id); blockedKeys.removeValue(forKey: id); settled.removeValue(forKey: id)
            }
        }
    }
}

struct DoseUndoBar: View {
    @ObservedObject var state: DoseLogState
    /// The person whose view shows this bar (nil: everyone). TWIN: Android RetainedDoses(memberId).
    var memberId: String? = nil
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // A committed dose whose answer was lost stays held, with Retry, on its own person's view.
            DoseLogState.HeldDoses(state: state, memberId: memberId)
            if let message = state.message {
                HStack { Text(message); Spacer(); Button("Undo") { state.undo() } }
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel("\(message). Undo within five seconds.")
                    .onReceive(NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)) { _ in state.flush() }
            }
        }
    }
}
