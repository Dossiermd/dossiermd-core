import SwiftUI

// Port of android ui/MoveOutDialog.kt. Form dialog → `.sheet` content (ios/PORTING.md).

// ↔ web MoveOutDialog.tsx / Android ui/MoveOutDialog.kt.
let BRIDGE_REQUEST_LABEL = "Send a connection request"
let BRIDGE_REQUEST_HINT = "The other family must accept the request and confirm the person before sharing starts."
let BRIDGE_REQUEST_SENT = "Connection request sent. Sharing starts after both confirmations."
func bridgeRequestMessage(_ connectionId: String?) -> String? {
    connectionId == nil ? nil : BRIDGE_REQUEST_SENT
}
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
    guard let api = error as? ApiError else { return "Couldn't move out — please try again." }
    switch api.status {
    case 403: return "You don't have permission to move this person out."
    case 400, 409: return personDepartureMessage(api.body) ?? "This person can't be moved out."
    default: return "Couldn't move out — please try again."
    }
}

/**
 * Move a login member out to their own personal family — a rare, heavy account action
 * (parity with the web move-out twin). Explains the effect, offers a "keep families
 * connected" toggle (default on), then reveals the NEW family's one-time recovery phrase
 * ONCE (same shown-once framing as the recovery-phrase reissue flow). On acknowledgement
 * [onMovedOut] refreshes the session/members so the person now shows as managed.
 */
struct MoveOutDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let memberName: String
    let onDismiss: () -> Void
    let onMovedOut: () -> Void
    /// The signed-in `/me`, so a passkey-only account knows up front (`passkeyNeededUpFront`).
    var me: Me? = nil
    var movingSelf = false

    @State private var keepConnected = true
    @State private var stays = "full_copy"
    @State private var phrase: String?
    @State private var bridgeMessage: String?
    @State private var error: String?
    @State private var busy = false
    @State private var password = ""
    @State private var totpCode = ""
    @State private var totpStatus: LoadState<TwoFAStatus> = .loading
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var reauth = ReauthPasskeyState()

    private var totpEnabled: Bool { totpStatus.value?.enabled == true }
    private var canSubmit: Bool {
        !busy && !password.isEmpty && (!totpEnabled || !totpCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }

    private func moveOut() {
        guard canSubmit else { return }
        busy = true
        error = nil
        let code = totpCode.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = MoveOutRequest(create_connection: keepConnected, retention: stays,
                                     password: password, totp_code: code.isEmpty ? nil : code)
        Task {
            do {
                let r = try await reauth.send(repo.api, familyId: familyId) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    return try await ownerCode.perform(repo, sending) { body in
                        try await repo.moveOutMember(familyId: familyId, memberId: memberId, body: body)
                    }
                }
                bridgeMessage = bridgeRequestMessage(r.connection_id)
                phrase = r.recovery_phrase
            } catch is CancellationError {
            } catch {
                self.error = moveOutFailureMessage(error)
            }
            busy = false
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        if let p = phrase {
                            Text(
                                "Give this phrase to \(memberName) and have them store it somewhere safe. For " +
                                "their security it won't be shown again."
                            )
                            .font(.subheadline)
                            .fontWeight(.semibold)
                            PhraseBlock(phrase: p)
                            if let bridgeMessage { MutedText(bridgeMessage) }
                            MutedText(
                                "Anyone with this phrase can restore their new family's data — treat it like " +
                                "a password."
                            )
                        } else {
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
                            // Moving yourself out links you to the family you leave; moving someone else, to their new one.
                            if keepConnected {
                                ConnectionScopeNotice(
                                    stage: .LINK,
                                    otherFamilyName: movingSelf ? me?.units.first { $0.id == familyId }?.name : "their new family"
                                )
                            }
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
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(phrase == nil ? "Move out to own family" : "Their new recovery phrase")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                if phrase == nil {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Cancel", action: onDismiss)
                            .disabled(busy)
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button(busy ? "Working…" : "Move out", action: moveOut)
                        .fontWeight(.semibold)
                        .disabled(!canSubmit || ownerCode.busy)
                    }
                } else {
                    ToolbarItem(placement: .confirmationAction) {
                        // Acknowledging the phrase is the point of no return for showing it again.
                        Button("I've saved it") {
                            onMovedOut()
                            onDismiss()
                        }
                        .fontWeight(.semibold)
                    }
                }
            }
        }
        // Once the one-time phrase is showing, the only exit is acknowledging it
        // (the Kotlin onDismissRequest guard).
        .interactiveDismissDisabled(busy || phrase != nil)
        .presentationDetents([.medium, .large])
        .loadTask(id: familyId, into: $totpStatus) { try await repo.api.twofaStatus() }
        .reauthPasskeyUpFront(reauth, me: me, twoFactorEnabled: totpStatus.value?.enabled)
        .onDisappear { ownerCode.clear(); password = ""; totpCode = "" }
    }
}
