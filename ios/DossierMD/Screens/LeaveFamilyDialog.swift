import SwiftUI

// TWIN: Android ui/LeaveFamilyDialog.kt ↔ web/components/LeaveFamilyDialog.tsx.
// Both draft and receipt live above family-scoped navigation; secrets are never persisted.
struct LeaveFamilyDraft {
    let familyId: String
    let familyName: String
    var family: ClosePreviewShared? = nil
    var onLeft: () -> Void = {}
}

/// Moving out lives in the same root sheet: the person page closes its own as soon as the moved
/// person is read again, which can be before the answer arrives.
struct MoveOutDraft {
    let familyId: String
    let memberId: String
    let memberName: String
    var onMovedOut: () -> Void = {}
}

struct MovedOut { let requestSent: Bool }

// ↔ web LeaveFamilyResultProvider.tsx / Android ui/LeaveFamilyDialog.kt.
let MOVED_OUT_TITLE = "Your new family is ready"
let MOVED_OUT_BODY = "You now have your own family with a copy of your data. It has its own recovery phrase, shown once below."
let MOVE_OUT_UNCONFIRMED_TITLE = "Check your families"
let MOVE_OUT_UNCONFIRMED = "We couldn't confirm the move. If you now have your own family, make a new recovery phrase for it in Settings → Security."

struct AcceptedLeave {
    // TWIN: Android ui/LeaveFamilyDialog.kt AcceptedLeave; one login owns this memory-only receipt.
    let userId: String
    let familyId: String
    let familyName: String
    let result: LeaveFamilyOut
    let onDismiss: () -> Void
    /// Set when the person moved out into their own new family, which has its own wording.
    var movedOut: MovedOut? = nil
    /// The answer was lost: there may be a new family, whose phrase was lost with it.
    var unconfirmed = false
}

/// What the form says when the device refused before any request; nil when one was sent.
func departureNotSent(_ error: Error) -> String? {
    if error is KnownOfflineError { return isAppLocked(error) ? APP_LOCKED_WRITE_MESSAGE : OFFLINE_WRITE_MESSAGE }
    return (error as? OpaqueAccount.Refusal)?.message
}

extension MainViewModel {
    /// Send a departure that makes a new family. A lost answer goes to [LeaveFamilyResultHost] like
    /// the answer itself: by the time it is known to be lost, the form may be gone.
    @MainActor func sendDeparture<T>(userId: String, familyId: String, familyName: String,
                                     _ call: () async throws -> T) async throws -> T {
        do { return try await call() } catch {
            if outcomeUnknown(error), departureNotSent(error) == nil {
                acceptLeave(AcceptedLeave(userId: userId, familyId: familyId, familyName: familyName,
                                          result: LeaveFamilyOut(), onDismiss: {}, unconfirmed: true))
            }
            throw error
        }
    }
}

func leaveFamilyConfirmEnabled(
    family: ClosePreviewShared?, newOwner: String?, password: String,
    totpEnabled: Bool, totpCode: String, busy: Bool
) -> Bool {
    guard !busy, let family, !password.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
    return (!family.is_last_owner || family.candidates.contains { $0.user_id == newOwner }) &&
        (!totpEnabled || !totpCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
}

func leaveFamilyFailureMessage(_ error: Error) -> String {
    let unknown = "We couldn't confirm whether you left. Check your families before trying again."
    // Nothing was sent: the passkey prompt failed or was cancelled.
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    if let message = departureNotSent(error) { return message }
    if isPasskeyRequired(error) { return PASSKEY_REQUIRED }
    guard let api = error as? ApiError, !outcomeUnknown(error) else { return unknown }
    let detail = api.detail ?? ""
    if detail.contains("nothing_to_copy") {
        return "You don't have a person record in this family to copy. Turn off the copy option to leave."
    }
    if detail.contains("sole_login") { return "You are the only login in this family. Use Delete this family in Your data to remove it." }
    if detail.contains("no_owner_left") { return ErasureCopy.noOwnerLeft }
    if detail.contains("new_owner_required") { return "Choose a new owner before leaving this family." }
    if detail.contains("membership_changed") { return "Your family memberships changed. Review the updated choices and confirm again." }
    if api.status == 400, detail.localizedCaseInsensitiveContains("password") { return "That password didn't match." }
    if let message = reauthFactorMessage(api) { return message }
    return detail.isEmpty ? "Couldn't leave this family. Try again." : detail
}

/// Any membership may leave, including a viewer or an unclaimed login.
struct LeaveFamilyDialog: View {
    @ObservedObject var vm: MainViewModel
    let familyId: String
    let familyName: String
    let onDismiss: () -> Void
    var family: ClosePreviewShared? = nil
    var onLeft: () -> Void = {}

    @State private var preview: LoadState<ClosePreviewOut> = .loading
    @State private var totpStatus: LoadState<TwoFAStatus> = .loading
    @State private var refresh = 0
    @State private var stays = "everything"
    @State private var takeCopy = false
    @State private var newOwner: String?
    @UntilLock private var password = ""
    @UntilLock private var totpCode = ""
    @State private var busy = false
    @State private var error: String?
    @StateObject private var ownerCode = SigninLinkState()
    @StateObject private var retries = AuthRetryState()
    @StateObject private var reauth = ReauthPasskeyState()

    private var current: ClosePreviewShared? {
        preview.value?.shared.first { $0.family_id == familyId } ?? (refresh == 0 ? family : nil)
    }

    private func leave() {
        guard ownerCode.canSubmit(retries, "leave"), case .LoggedIn(let session) = vm.auth else { return }
        let userId = session.me.id
        guard leaveFamilyConfirmEnabled(family: current, newOwner: newOwner, password: password,
                                       totpEnabled: totpStatus.value?.enabled == true, totpCode: totpCode, busy: busy) else { return }
        let code = totpCode.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = LeaveFamilyRequest(stays: stays, take_copy: takeCopy,
                                        new_owner_user_id: current?.is_last_owner == true ? newOwner : nil,
                                        accept_no_owner: current?.left_without_owner == true,
                                        password: password, totp_code: code.isEmpty ? nil : code)
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                // Security review: a passkey-only account confirms with its passkey too.
                try await reauth.send(vm.repo.api, familyId: familyId) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    try await ownerCode.perform(vm.repo, sending) { body in
                        let send = { try await boundedFormWrite { [repo = vm.repo] in try await repo.rawApi.leaveFamily(familyId, body) } }
                        let result = body.take_copy
                            ? try await vm.sendDeparture(userId: userId, familyId: familyId, familyName: familyName, send)
                            : try await send()
                        // Accepted as the answer lands, whatever happened to this form: it may hold the
                        // only copy of a phrase. The SAME root sheet then shows the result. A family
                        // switch cannot discard it or cancel adoption.
                        vm.acceptLeave(AcceptedLeave(userId: userId, familyId: familyId, familyName: familyName, result: result, onDismiss: onLeft))
                    }
                }
                onDismiss()
            } catch is CancellationError { return
            } catch {
                retries.record("leave", error)
                self.error = leaveFamilyFailureMessage(error)
                if let api = error as? ApiError, !outcomeUnknown(error),
                   api.status == 409 || api.detail?.contains("new_owner_required") == true { refresh += 1 }
            }
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("Choose what stays with this family. You lose access as soon as you leave. Your account stays open.")
                        if let current {
                            StaysChooser(selected: stays, onSelect: { stays = $0 }, enabled: !busy)
                            Toggle("Take a copy into a new personal family", isOn: $takeCopy)
                                .disabled(busy)
                                .accessibilityLabel("Take a copy into a new personal family")
                            if current.left_without_owner { Text(noOwnerWarning(familyName)) }
                            if current.is_last_owner {
                                NewOwnerPicker(candidates: current.candidates, selected: newOwner, enabled: !busy) { newOwner = $0 }
                            }
                            SecureInput("Your password", text: $password).disabled(busy)
                            ReauthPasskeyNote(reauth: reauth)
                            SigninCodeEntry(repo: vm.repo, state: ownerCode, disabled: busy)
                            AuthRetryNotice(state: retries, action: "leave")
                            if totpStatus.value?.enabled == true {
                                Field("Authentication code", text: $totpCode, keyboard: .numberPad).disabled(busy)
                            }
                            MutedText(ErasureCopy.notReached)
                        } else if preview.error != nil {
                            MutedText("Couldn't check this family's owners.")
                            Button("Retry") { retryRead { refresh += 1 } }
                        } else if preview.isLoading {
                            ProgressView()
                        } else {
                            MutedText("You are the only login in this family. Use Delete this family in Your data to remove it.")
                        }
                        if let error { WriteErrorText(message: error) }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Leave \(familyName)?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { ownerCode.clear(); onDismiss() }.disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Leaving…" : "Leave family", action: leave)
                        .disabled(!ownerCode.canSubmit(retries, "leave") || !leaveFamilyConfirmEnabled(family: current, newOwner: newOwner, password: password,
                                                           totpEnabled: totpStatus.value?.enabled == true, totpCode: totpCode, busy: busy))
                }
            }
        }
        .loadTask(id: refresh, into: $preview) { try await vm.repo.api.closeAccountPreview() }
        .loadTask(id: familyId, into: $totpStatus) { try await vm.repo.api.twofaStatus() }
        .reauthPasskeyUpFront(reauth, me: signedInMe(vm), twoFactorEnabled: totpStatus.value?.enabled)
        .interactiveDismissDisabled(busy)
        .presentationDetents([.medium, .large])
        .onDisappear { ownerCode.clear(); password = ""; totpCode = "" }
    }
}

/// One root sheet for draft → result, outside navigation and write/owner gates. This also avoids
/// presenting a second sheet while the source sheet is still dismissing in SwiftUI.
struct LeaveFamilyResultHost: View {
    @ObservedObject var vm: MainViewModel

    /// The sheet stays up behind the app lock, also when the answer replaces the form there: a sheet
    /// still closing at the unlock would report a dismissal and drop the recovery phrase.
    private var waiting: Bool {
        guard !vm.locked || vm.keepsShellBehindLock, case .LoggedIn = vm.auth else { return false }
        return vm.leavingFamily != nil || vm.movingOut != nil || (vm.locked && vm.acceptedLeave != nil)
    }

    var body: some View {
        Color.clear.frame(width: 0, height: 0)
            .sheet(isPresented: Binding(
                get: { waiting || vm.canPresentAcceptedLeave },
                set: { presented in
                    if !presented, !vm.locked, case .LoggedIn = vm.auth {
                        vm.leavingFamily = nil
                        vm.movingOut = nil
                        vm.dismissAcceptedLeave()
                    }
                }
            )) {
                if vm.canPresentAcceptedLeave, let accepted = vm.acceptedLeave {
                    LeaveFamilyResult(vm: vm, accepted: accepted)
                        .id(accepted.familyId)
                } else if let draft = vm.leavingFamily {
                    LeaveFamilyDialog(vm: vm, familyId: draft.familyId, familyName: draft.familyName,
                                      onDismiss: { vm.leavingFamily = nil }, family: draft.family, onLeft: draft.onLeft)
                } else if let draft = vm.movingOut {
                    MoveOutDialog(vm: vm, familyId: draft.familyId, memberId: draft.memberId, memberName: draft.memberName,
                                  onDismiss: { vm.movingOut = nil }, onMovedOut: draft.onMovedOut)
                } else {
                    Color.brandBackground.interactiveDismissDisabled() // The result shows at the unlock.
                }
            }
    }
}

private struct LeaveFamilyResult: View {
    @ObservedObject var vm: MainViewModel
    let accepted: AcceptedLeave
    @State private var completed = false

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(accepted.unconfirmed ? MOVE_OUT_UNCONFIRMED : accepted.movedOut != nil ? MOVED_OUT_BODY : "You have left \(accepted.familyName).")
                        if accepted.movedOut?.requestSent == true { Text(BRIDGE_REQUEST_SENT) }
                        if let requestId = accepted.result.request_id {
                            Text(completed ? "Your data has been deleted according to your choice." :
                                 "Your data is being deleted according to your choice. Your access to this family has ended.")
                            ErasureStatusCard(requestId: requestId, load: vm.repo.api.erasureRequest, onCompleted: { completed = true })
                        }
                        if accepted.movedOut == nil && !accepted.unconfirmed { MutedText(ErasureCopy.notReached) }
                        LeaveSessionRefreshStatus(vm: vm)
                        if let phrase = accepted.result.recovery_code {
                            Text("Save your recovery phrase").font(.headline)
                            MutedText("Save this recovery phrase. If you forget your password and have no other signed-in device, you need it to reset your password and keep your records. It won't be shown again.")
                            PhraseBlock(phrase: phrase)
                            Button("Copy recovery phrase") { copyShareText(phrase, sensitive: true) }.buttonStyle(.bordered)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(accepted.unconfirmed ? MOVE_OUT_UNCONFIRMED_TITLE : accepted.movedOut != nil ? MOVED_OUT_TITLE : "You have left the family")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button(accepted.result.recovery_code == nil ? "Done" : "I've written it down") { vm.dismissAcceptedLeave() }
                }
            }
        }
        // Acknowledgement is always enabled, even if refresh failed or is still running.
        .interactiveDismissDisabled(accepted.result.recovery_code != nil)
        .presentationDetents([.medium, .large])
    }
}

struct LeaveSessionRefreshStatus: View {
    @ObservedObject var vm: MainViewModel

    var body: some View {
        if vm.leaveSessionRefreshing { MutedText("Refreshing your account…") }
        else if vm.leaveSessionRefreshFailed {
            MutedText("Couldn't refresh your account. Try again.")
            Button("Retry account refresh") { vm.refreshAfterLeave() }.buttonStyle(.bordered)
        }
    }
}

struct FamiliesCard: View {
    @ObservedObject var vm: MainViewModel
    let onOpenData: () -> Void
    @State private var preview: LoadState<ClosePreviewOut> = .loading
    @State private var refresh = 0

    var body: some View {
        SectionCard("Families") {
            if vm.acceptedLeave == nil { LeaveSessionRefreshStatus(vm: vm) }
            MutedText("Leave a shared family and choose what stays behind. Your account stays open.")
            if let loaded = preview.value {
                ForEach(loaded.shared, id: \.family_id) { family in
                    Text(family.name)
                    Button("Leave family…") {
                        vm.leavingFamily = LeaveFamilyDraft(familyId: family.family_id, familyName: family.name, family: family)
                    }.buttonStyle(.bordered)
                }
                if loaded.shared.isEmpty { MutedText("You have no shared families to leave.") }
                if !loaded.erase.isEmpty {
                    MutedText("For a family only you can sign into, use Delete this family in Your data to remove it.")
                    Button("Your data", action: onOpenData)
                }
            } else if preview.error != nil {
                MutedText("Couldn't load your families.")
                Button("Retry") { retryRead { refresh += 1 } }
            } else { ProgressView() }
        }
        .loadTask(id: "\(refresh)|\(vm.leaveSessionRefreshing)", into: $preview) { try await vm.repo.api.closeAccountPreview() }
    }
}
