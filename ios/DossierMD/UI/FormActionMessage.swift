import SwiftUI

/// Twin: Android ui/FormActionMessage.kt. Local proposal editing remains available offline.
func networkFormBlockReason(offline: Bool, localOnly: Bool = false) -> String? {
    offline && !localOnly ? "Saving needs a connection. Your draft stays here." : nil
}

/// Keep the reason in the form's pinned action region; reuse the canonical announced error.
struct FormActionMessage: View {
    let error: String?
    var blockedReason: String? = nil
    var onRetry: (() -> Void)? = nil
    var retryEnabled: Bool = true
    var failureRevision: Int = 0
    var retryLabel: String = "Retry"
    var onStartNewAfterReview: (() -> Void)? = nil
    @State private var reviewingNewEntry = false

    var body: some View {
        if error != nil || blockedReason != nil || onRetry != nil || onStartNewAfterReview != nil {
            VStack(alignment: .leading, spacing: 8) {
                if let error {
                    WriteErrorText(message: error).id(failureRevision)
                } else if let blockedReason {
                    Text(blockedReason)
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                        .onAppear { AccessibilityNotification.Announcement(blockedReason).post() }
                        .onChange(of: blockedReason) { _, message in AccessibilityNotification.Announcement(message).post() }
                }
                if let onRetry { Button(retryLabel, action: onRetry).disabled(!retryEnabled).frame(minHeight: 44) }
                if onStartNewAfterReview != nil {
                    Button("Start a new entry") { reviewingNewEntry = true }.frame(minHeight: 44)
                }
            }
            .confirmationDialog("Start a new entry?", isPresented: $reviewingNewEntry, titleVisibility: .visible) {
                Button("Start new entry") { onStartNewAfterReview?() }
                Button("Keep this entry", role: .cancel) {}
            } message: {
                Text("Check your saved history first. This entry may already have been saved. Starting again could create a duplicate.")
            }
        }
    }
}
