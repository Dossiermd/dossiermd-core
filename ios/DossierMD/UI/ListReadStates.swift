import SwiftUI

// Failed-read states shared by every list, section and viewer.
// Twin: Android ui/design/ListReadStates.kt.

/// What a list says when its read failed. Twin of Android `ListState`'s default error.
let LIST_READ_ERROR = "Couldn't load this list. Nothing has been lost — this only reads what is already saved."

/// One section's failed read, in the sentence web and Android use (`sectionReadError`), or in the
/// section's own sentence where Android has one.
struct SectionReadError: View {
    let message: String
    let onRetry: () -> Void

    init(_ subject: String, onRetry: @escaping () -> Void) {
        self.init(message: emergencySectionError(subject), onRetry: onRetry)
    }

    init(message: String, onRetry: @escaping () -> Void) {
        self.message = message
        self.onRetry = onRetry
    }

    var body: some View {
        PollReadError(message: message, checking: false, retryLabel: "Try again", onRetry: onRetry)
    }
}

/// The ONE failed-read view: said where the rows are — above what they last showed, or instead of
/// them — with a Retry that reads again now. A failed read is never rendered as "nothing here".
/// Twin of Android `SectionReadError` (ui/design/ListReadStates.kt).
struct PollReadError: View {
    let message: String
    let checking: Bool
    var retryLabel = "Retry"
    var failure: ReadFailure? = nil
    var includeReason = false
    var succeededAt: Int64? = nil
    /// White on the image viewers' black background.
    var onDark = false
    var onRetry: (() -> Void)?
    @State private var explicit = false
    @State private var wasChecking = false
    // Twins: web LoadError ↔ Android SectionReadError. Current copy is independent of repeat announcements.
    @State private var announced = ""

    private var text: String {
        [message, includeReason ? failure.map(readFailureMessage) : nil].compactMap { $0 }.joined(separator: " ")
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(text)
                .font(.footnote)
                .foregroundStyle(onDark ? Color.white : Color.brandDestructive)
                .fixedSize(horizontal: false, vertical: true)
                .onAppear { announced = text; wasChecking = checking; AccessibilityNotification.Announcement(text).post() }
            if let succeededAt {
                Text("Last loaded \(fmtInstant(succeededAt))")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let reference = sanitizeRequestId(failure?.requestId) {
                Text("Reference: \(reference)")
                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let onRetry {
                Button {
                    explicit = true; retryRead(onRetry)
                } label: {
                    Text(checking ? "Checking…" : retryLabel).frame(minWidth: 44, minHeight: 44)
                }
                .buttonStyle(.plain).foregroundStyle(onDark ? Color.white : Color.brandPrimary)
                .accessibilityHint(message)
                .disabled(checking)
            }
        }
        .onChange(of: [text, checking ? "checking" : "settled"]) { _, _ in
            let repeated = wasChecking && !checking && explicit
            wasChecking = checking
            if repeated { explicit = false }
            if announced != text || repeated {
                announced = text
                AccessibilityNotification.Announcement(text).post()
            }
        }
    }
}
