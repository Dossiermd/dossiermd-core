import SwiftUI

// Port of android ui/MoveOutDialog.kt. Form dialog → `.sheet` content (ios/PORTING.md).

// ↔ web MoveOutDialog.tsx / Android ui/MoveOutDialog.kt.
let BRIDGE_REQUEST_LABEL = "Send a connection request"
let BRIDGE_REQUEST_HINT = "The other family must accept the request and confirm the person before sharing starts."
let BRIDGE_REQUEST_SENT = "Connection request sent. Sharing starts after both confirmations."
// Moving out needs the password (+ code) like leave. ↔ web MoveOutDialog / Android MoveOutDialog.kt.
let MOVE_OUT_REAUTH_HINT = "Confirm it's you. Your new family gets its own recovery phrase."

/// Labelled secure-surface phrase block (matches the recovery-phrase reissue framing).
struct PhraseBlock: View {
    let phrase: String

    var body: some View {
        Text(phrase)
            .font(.headline)
            .fontWeight(.medium)
            .padding(12)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted))
    }
}

// TWIN: Android ui/MoveOutDialog.kt; serverDetail owns structured display details.
func moveOutFailureMessage(_ error: Error) -> String {
    if let reauth = reauthRefusalMessage(error) { return reauth }
    // A lost answer may have made the new family, whose phrase went with it.
    guard let api = error as? ApiError, !outcomeUnknown(error) else { return MOVE_OUT_UNCONFIRMED }
    switch api.status {
    case 403: return "You don't have permission to move this person out."
    case 400, 409: return personDepartureMessage(api.body) ?? "This person can't be moved out."
    default: return "Couldn't move out — please try again."
    }
}

/**
 * Move yourself out to your own personal family: a rare, heavy account action (parity with the web
 * move-out twin; the server refuses anyone else's move). Shown by [LeaveFamilyResultHost], above the
 * pages; the same root sheet then shows the new family's one-time recovery phrase.
 */
struct MoveOutDialog: View {
    @ObservedObject var vm: MainViewModel
    let familyId: String
    let memberId: String
    let memberName: String
    let onDismiss: () -> Void
    var onMovedOut: () -> Void = {}

    @State private var keepConnected = true
    @State private var stays = "full_copy"
    @State private var error: String?
    @State private var busy = false
    @State private var password = ""
    @State private var totpCode = ""
    @State private var totpStatus: LoadState<TwoFAStatus> = .loading
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var reauth = ReauthPasskeyState()

    private var repo: DossierMDRepository { vm.repo }
    private var me: Me? { signedInMe(vm) }
    private var familyName: String? { me?.units.first { $0.id == familyId }?.name }
    private var totpEnabled: Bool { totpStatus.value?.enabled == true }
    private var canSubmit: Bool {
        !busy && !password.isEmpty && (!totpEnabled || !totpCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }

    private func moveOut() {
        // The login that asks: an answer that lands after it ended is shown to nobody.
        guard canSubmit, let userId = me?.id else { return }
        let leaving = familyName ?? ""
        busy = true
        error = nil
        let code = totpCode.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = MoveOutRequest(create_connection: keepConnected, retention: stays,
                                     password: password, totp_code: code.isEmpty ? nil : code)
        Task {
            do {
                try await reauth.send(repo.api, familyId: familyId) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    try await ownerCode.perform(repo, sending) { body in
                        let r = try await vm.sendDeparture(userId: userId, familyId: familyId, familyName: leaving) {
                            try await repo.moveOutMember(familyId: familyId, memberId: memberId, body: body)
                        }
                        // As the answer lands: a form that is gone retires its attempt, not the phrase.
                        vm.acceptLeave(AcceptedLeave(
                            userId: userId, familyId: familyId, familyName: leaving,
                            result: LeaveFamilyOut(copy_family_id: r.new_family_id, recovery_code: r.recovery_phrase),
                            onDismiss: onMovedOut, movedOut: MovedOut(requestSent: r.connection_id != nil)
                        ))
                    }
                }
                onDismiss()
            } catch {
                // The result host has it, also when this form was hidden while it waited.
                if vm.acceptedLeave != nil { onDismiss() } else { self.error = moveOutFailureMessage(error) }
            }
            busy = false
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        MutedText(
                            "This gives \(memberName) their own personal family, seeded with a copy of " +
                            "their health data, and detaches their login from this family. Choose " +
                            "what stays in this family."
                        )
                        StaysChooser(selected: stays, onSelect: { stays = $0 }, options: RETENTION_OPTIONS.map { ($0.value, $0.label) },
                                     hints: Dictionary(uniqueKeysWithValues: RETENTION_OPTIONS.map { ($0.value, $0.hint) }), enabled: !busy)
                        MutedText("Their journal always moves with them and stays private to them — this family can't open it afterwards.")
                        if stays != "full_copy" {
                            MutedText("Medical data recorded here will be removed from this family — their copy moves with them.")
                        }
                        ToggleRow(label: BRIDGE_REQUEST_LABEL, checked: keepConnected) {
                            keepConnected = $0
                        }
                        .disabled(busy)
                        MutedText(
                            BRIDGE_REQUEST_HINT
                        )
                        if keepConnected { ConnectionScopeNotice(stage: .LINK, otherFamilyName: familyName) }
                        MutedText(MOVE_OUT_REAUTH_HINT)
                        SecureInput("Your password", text: $password).disabled(busy)
                        if totpEnabled {
                            Field("Authentication code", text: $totpCode, keyboard: .numberPad).disabled(busy)
                        }
                        ReauthPasskeyNote(reauth: reauth)
                        SigninCodeEntry(repo: repo, state: ownerCode, disabled: busy)
                        if let error {
                            Text(error)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Move out to own family")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel", action: onDismiss)
                        .disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Working…" : "Move out", action: moveOut)
                        .fontWeight(.semibold)
                        .disabled(!canSubmit || ownerCode.busy)
                }
            }
        }
        .interactiveDismissDisabled(busy)
        .presentationDetents([.medium, .large])
        .loadTask(id: familyId, into: $totpStatus) { try await repo.api.twofaStatus() }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: totpStatus.value?.enabled)
        .onDisappear { ownerCode.clear(); password = ""; totpCode = "" }
    }
}
