import SwiftUI
import Combine

/// Twin of Android OfflineWorkoutEntry: one canonical logger, no partial-history analytics.
struct OfflineWorkoutEntry: View {
    let repo: DossierMDRepository
    let session: Session
    let memberId: String
    let view: String
    let onShowHistory: () -> Void
    @ObservedObject private var offline = OfflineState.shared
    @State private var open = false
    @State private var draft: WorkoutDraftData?
    // The offline logger is the same workout cover: Log/Resume is its launcher, and a
    // routed quick-add "Workout" claims the shell's Add launch.
    @Environment(\.focusHandoff) private var focusHost
    @Environment(\.focusRoute) private var focusRoute
    @StateObject private var logAnchor = FocusAnchor()
    @StateObject private var cover = FocusPresentation()

    private func reloadDraft() {
        draft = WorkoutDraftStore.load().flatMap {
            $0.familyId == session.activeFamilyId && $0.memberId == memberId &&
                ($0.ownerUserId == nil || $0.ownerUserId == session.me.id) ? $0 : nil
        }
    }

    var body: some View {
        ScreenColumn("Exercise") {
            MutedText("Workout history and analytics need a connection.")
            if !offline.offline && !open { Button("Show history", action: onShowHistory) }
            if canEdit(session) {
                Button(draft == nil ? "Log workout" : "Resume workout") {
                    focusHost?.open(cover, from: logAnchor.target, route: focusRoute)
                    open = true
                }
                .focusReturnTarget(logAnchor)
                .accessibilityIdentifier("workout-log")
            }
            PendingWorkouts(repo: repo, familyId: session.activeFamilyId, memberId: memberId, editable: canEdit(session))
        }
        .onAppear { reloadDraft() }
        .consumeQuickAdd("workout") {
            if canEdit(session) {
                reloadDraft()
                focusHost?.open(cover, from: nil, route: focusRoute)
                open = true
            }
        }
        .fullScreenCover(isPresented: $open, onDismiss: { focusHost?.dismissed(cover) }) {
            AddWorkoutDialog(repo: repo, familyId: session.activeFamilyId, memberId: memberId,
                day: draft?.day ?? today(), existing: nil, priorSessions: [],
                prefillActivity: defaultActivityForView(view), live: draft?.live ?? false, initialDraft: draft,
                onDismiss: { open = false; reloadDraft() }, onSaved: { open = false; reloadDraft() }, historyAvailable: false)
            .focusPresented(cover)
        }
    }
}

private struct PendingWorkoutReceipt: Identifiable {
    let entry: OfflineQueue.PendingWrite
    let body: WorkoutSessionCreate
    var id: String { entry.idempotencyKey }
}

struct PendingWorkouts: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let editable: Bool
    @State private var rows: [PendingWorkoutReceipt] = []
    @State private var refresh = 0
    @State private var error: String?
    @State private var discard: String?
    // The person `rows` were read for. Twin of Android ExerciseScreen's `key(fid, memberId)`
    // around PendingWorkouts: another person's queued workouts must not stay on screen while
    // this person's snapshot is read.
    @State private var loadedFor: String?

    private func change(_ operation: @escaping (OfflineQueue) async throws -> Void) {
        guard let queue = repo.offlineQueue() else { return }
        Task {
            do { try await operation(queue); refresh += 1 }
            catch { self.error = "Could not update saved workout. Please retry." }
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(rows) { receipt in
                VStack(alignment: .leading, spacing: 8) {
                    Text(receipt.body.title ?? "Workout").font(.headline)
                    Text(fmtDate(receipt.body.performed_on))
                    if receipt.entry.failureStatus != nil || receipt.entry.retryBlockedReason != nil {
                        if receipt.entry.retryBlockedReason != nil { Text("Saved on this device · check your saved history") }
                        else if let status = receipt.entry.failureStatus { Text("Could not sync (\(status)) · saved on this device") }
                        DisclosureGroup("Review saved workout") {
                            if let start = receipt.body.started_at { Text("Started: \(fmtDateTime(start))") }
                            if let end = receipt.body.ended_at { Text("Ended: \(fmtDateTime(end))") }
                            if let duration = receipt.body.duration_min { Text("Duration: \(duration) minutes") }
                            ForEach(Array(receipt.body.exercises.enumerated()), id: \.offset) { _, exercise in
                                Text(exercise.name)
                                ForEach(Array(exercise.sets.enumerated()), id: \.offset) { _, set in
                                    Text([set.reps.map { "\($0) reps" }, set.weight.map { "\($0) kg" },
                                        set.duration_seconds.map { "\($0) seconds" }, set.distance_m.map { "\($0) m" }]
                                        .compactMap { $0 }.joined(separator: " · "))
                                }
                            }
                            Text(receipt.body.notes ?? "")
                        }
                        if editable { HStack {
                            if receipt.entry.retryBlockedReason == nil {
                                Button("Retry sync") { change { q in
                                    guard let current = await q.snapshot().first(where: { $0.idempotencyKey == receipt.id }),
                                        current.retryBlockedReason == nil, current.confirmedId == nil else { return }
                                    try await q.setFailure(receipt.id, nil)
                                    if try await q.prepareForSend(receipt.id, q.retryClock.wallMs()) != nil { OfflineReplay.schedule(userRetry: true) }
                                } }
                            }
                            Button("Discard", role: .destructive) { discard = receipt.id }
                        } }
                    } else { Text("Saved on this device · awaiting sync") }
                }.padding().background(Color.brandBackground).clipShape(RoundedRectangle(cornerRadius: 12))
            }
            if let error { Text(error).foregroundStyle(.red) }
        }
        .task(id: "\(familyId)|\(memberId)|\(refresh)") {
            let owner = "\(familyId)|\(memberId)"
            if loadedFor != owner {
                rows = []
                error = nil
                loadedFor = owner
            }
            guard let queue = repo.offlineQueue() else { rows = []; return }
            let captured = await queue.snapshot()
            guard !Task.isCancelled, repo.offlineQueue() === queue else { return }
            rows = captured.filter { $0.kind == "workout" && $0.familyId == familyId }.compactMap { entry in
                guard let body = try? JSONDecoder().decode(WorkoutSessionCreate.self, from: Data(entry.bodyJson.utf8)),
                      body.member_id == memberId else { return nil }
                return PendingWorkoutReceipt(entry: entry, body: body)
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: OfflineQueue.didChange).receive(on: RunLoop.main)) { _ in refresh += 1 }
        .alert("Discard saved workout?", isPresented: Binding(get: { discard != nil }, set: { if !$0 { discard = nil } })) {
            Button("Discard", role: .destructive) {
                if let id = discard { change { q in try await q.remove(id) } }; discard = nil
            }
            Button("Keep", role: .cancel) { discard = nil }
        } message: { Text("This removes the copy on this device. It may already be in your saved history.") }
    }
}
