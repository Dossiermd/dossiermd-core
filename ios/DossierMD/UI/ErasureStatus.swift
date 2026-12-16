import SwiftUI
import UIKit

// TWIN: web/src/lib/erasure.ts ↔ Android ui/ErasureStatus.kt.
// Keep the copy and completion rule identical across all three clients.
enum ErasureCopy {
    static let deleting = "Deleting…"
    static let deleted = "Deleted"
    static let closed = "Your account is closed. Deletion finishes within minutes."
    static let notReached = "Copies you downloaded, and emails already sent, aren't affected."
}

let erasurePollSeconds: UInt64 = 3

func erasureDone(_ status: String) -> Bool { status == "completed" }

/// Poll only while mounted. A stuck request is still unfinished; transient read failures
/// retain the last status and retry, rather than implying deletion completed.
struct ErasureStatusCard: View {
    let requestId: String
    let load: (String) async throws -> ErasureRequestOut
    var onCompleted: () -> Void = {}

    @State private var status = "accepted"
    @State private var error: String?

    var body: some View {
        SectionCard {
            Text(erasureDone(status) ? ErasureCopy.deleted : ErasureCopy.deleting)
                .font(.headline)
                .accessibilityAddTraits(.updatesFrequently)
            if let error { MutedText(error) }
        }
        .task(id: requestId) {
            status = "accepted"
            error = nil
            while !Task.isCancelled {
                guard let result = await LoadState<ErasureRequestOut>.bounded({
                    try await load(requestId)
                }) else { return }
                if let request = result.value {
                    status = request.status
                    error = nil
                } else {
                    error = result.error
                }
                if erasureDone(status) {
                    UIAccessibility.post(notification: .announcement, argument: ErasureCopy.deleted)
                    onCompleted()
                    return
                }
                do {
                    try await Task.sleep(nanoseconds: erasurePollSeconds * 1_000_000_000)
                } catch { return }
            }
        }
    }
}

// TWIN: Android ui/ErasureStatus.kt. Family and person deletion share this receipt.
struct ErasureStatusDialog: View {
    let requestId: String
    let pendingTitle: String
    let completedTitle: String
    let load: (String) async throws -> ErasureRequestOut
    let onDismiss: (Bool) -> Void
    @State private var completed = false

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        ErasureStatusCard(requestId: requestId, load: load, onCompleted: { completed = true })
                        MutedText(ErasureCopy.notReached)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(completed ? completedTitle : pendingTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button(completed ? "Done" : "Close") { onDismiss(completed) }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }
}
