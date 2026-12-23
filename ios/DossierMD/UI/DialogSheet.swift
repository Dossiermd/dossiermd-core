import SwiftUI

/// Shared sheet chrome for the form dialogs (the `AlertDialog` → `.sheet` substitution): inline
/// title, Cancel, and a validity-gated Save over a scrollable field column. One copy for the
/// write dialogs (Screens/WriteDialogs.swift) and the nutrition dialogs (Screens/NutritionDialogs.swift),
/// which each kept a private copy; the union of their parameters, unchanged in
/// behaviour for either caller.
///
/// - `valid: nil` hides Save (some nutrition modes carry their own confirm); `false` shows it disabled.
/// - A save in flight (`busy`) blocks Save and dismissal; an unresolved result asks before leaving.
/// - The title is the presentation's own heading (`presentationHeading()`): a nested child that
///   closes without its launcher returns here. The chrome never finishes a focus flow itself — the
///   presenting `.sheet`'s `onDismiss` does, after the sheet has actually gone.
struct DialogSheet<Content: View>: View {
    let title: String
    let saveLabel: String
    let valid: Bool?
    // A save in flight blocks Save and dismissal; an unresolved result confirms deliberate leave.
    let busy: Bool
    // Why the last save failed. The fields stay as typed, for a retry under the same key.
    let error: String?
    let blockedReason: String?
    let editsLocked: Bool
    let unresolved: Bool
    let onRetry: (() -> Void)?
    let failureRevision: Int
    let onStartNewAfterReview: (() -> Void)?
    // False disables Cancel without the busy label (an estimate or catalogue write the
    // caller still holds). Swipe dismissal stays the caller's `interactiveDismissDisabled`.
    let dismissEnabled: Bool
    // Holds the fields as sent while Save stays on offer (an edit sheet, see `init(edit:)`).
    private var fieldsLocked = false
    let onDismiss: () -> Void
    let onSave: () -> Void
    @ViewBuilder let content: () -> Content
    @State private var leaving = false

    init(
        title: String,
        saveLabel: String = "Save",
        valid: Bool?,
        busy: Bool = false,
        error: String? = nil,
        blockedReason: String? = nil,
        editsLocked: Bool = false,
        unresolved: Bool = false,
        onRetry: (() -> Void)? = nil,
        failureRevision: Int = 0,
        onStartNewAfterReview: (() -> Void)? = nil,
        onDismiss: @escaping () -> Void,
        onSave: @escaping () -> Void,
        dismissEnabled: Bool = true,
        @ViewBuilder content: @escaping () -> Content
    ) {
        self.title = title
        self.saveLabel = saveLabel
        self.valid = valid
        self.busy = busy
        self.error = error
        self.blockedReason = blockedReason
        self.editsLocked = editsLocked
        self.unresolved = unresolved
        self.onRetry = onRetry
        self.failureRevision = failureRevision
        self.onStartNewAfterReview = onStartNewAfterReview
        self.dismissEnabled = dismissEnabled
        self.onDismiss = onDismiss
        self.onSave = onSave
        self.content = content
    }

    /// An edit sheet sent by `sendEdit`. After a save that may be stored, the fields stay as sent
    /// (the server acts on some of them once, such as a cause of death), Save sends the same edit
    /// again, and leaving goes through [onSaved] so the page behind reads again.
    init(title: String, saveLabel: String = "Save", valid: Bool, edit: CreateSubmit, blockedReason: String? = nil,
         onDismiss: @escaping () -> Void, onSaved: @escaping () -> Void, onSave: @escaping () -> Void,
         @ViewBuilder content: @escaping () -> Content) {
        self.init(title: title, saveLabel: saveLabel, valid: valid, busy: edit.saving, error: edit.error,
                  blockedReason: blockedReason, unresolved: edit.maybeStored,
                  onDismiss: edit.maybeStored ? onSaved : onDismiss, onSave: onSave, content: content)
        fieldsLocked = edit.maybeStored
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        content().disabled(editsLocked || fieldsLocked)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .safeAreaInset(edge: .top) {
                if error != nil || blockedReason != nil {
                    FormActionMessage(error: error, blockedReason: blockedReason, onRetry: onRetry, retryEnabled: !busy && blockedReason == nil, failureRevision: failureRevision, onStartNewAfterReview: onStartNewAfterReview)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(16)
                        .background(Color.brandCard)
                }
            }
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                // The inline title, drawn as the principal item so it can take VoiceOver focus.
                ToolbarItem(placement: .principal) {
                    Text(title)
                        .font(.headline)
                        .lineLimit(1)
                        .presentationHeading()
                        .accessibilityIdentifier("presentation-heading")
                }
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { if unresolved { leaving = true } else { onDismiss() } }.disabled(busy || !dismissEnabled)
                }
                ToolbarItem(placement: .confirmationAction) {
                    if let valid {
                        Button(busy ? "Saving…" : saveLabel, action: onSave)
                            .fontWeight(.semibold)
                            .disabled(!valid || busy || editsLocked || blockedReason != nil)
                    }
                }
            }
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(busy || unresolved)
        .presentationDetents([.medium, .large])
    }
}

/// One Save of an edit sheet whose write replaces what is stored (sending it twice is the same as
/// once, so it carries no retry key): a failure leaves the sheet open with its fields and
/// `submit.error`, and [onSaved] (close and read again) runs only once the server has answered.
/// TWIN: Android ui/FormWriteState.kt `FormWriteState.run`.
@MainActor func sendEdit(_ submit: Binding<CreateSubmit>, failure: String,
                         _ write: @escaping @MainActor () async throws -> Void,
                         onSaved: @escaping @MainActor () -> Void) {
    guard submit.wrappedValue.begin() != nil else { return }
    let sent = submit.wrappedValue.attempt
    Task { @MainActor in
        var maybeStored = false
        let refused = await runFormWrite(key: "edit", failure: failure,
            onFailure: { maybeStored = formWriteOutcomeUnknown($0) },
            failureMessage: { ($0 as? PartialWriteRefusal)?.message ?? formWriteFailureMessage($0, $1) }
        ) { _ in try await write() }
        guard submit.wrappedValue.settle(attempt: sent, error: refused, maybeStored: maybeStored), refused == nil else { return }
        onSaved()
    }
}

extension View {
    /// The one question before a form closes over a save whose answer never arrived.
    /// TWIN: web components/LeaveFormDialog.tsx / Android ui/WriteDialogs.kt FormLeaveConfirmation.
    func leaveFormPrompt(_ isPresented: Binding<Bool>, onLeave: @escaping () -> Void) -> some View {
        confirmationDialog("This save hasn't been confirmed. Leave this form?", isPresented: isPresented, titleVisibility: .visible) {
            Button("Leave form", role: .destructive, action: onLeave)
            Button("Keep editing", role: .cancel) {}
        } message: { Text("Check your saved history before starting a new entry.") }
    }
}
