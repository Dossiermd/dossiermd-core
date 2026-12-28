import SwiftUI

func offersKeyChange(_ session: Session) -> Bool {
    session.role == "owner" && session.operatorFlag(FamilyKeyChange.FLAG)
}

private let WORKING: Set<String> = ["pending", "running"]

private extension View {
    /// The family's attempt, read again while one is waiting or running. A failed read keeps the
    /// last answer: without one the button stays off, and nothing claims "no change".
    func followsKeyChange(
        _ repo: DossierMDRepository, _ familyId: String, refresh: String, into state: Binding<FamilyKeyChangeOut?>
    ) -> some View {
        modifier(KeyChangeStateModifier(repo: repo, familyId: familyId, refresh: refresh, state: state))
    }
}

private struct KeyChangeStateModifier: ViewModifier {
    let repo: DossierMDRepository
    let familyId: String
    let refresh: String
    @Binding var state: FamilyKeyChangeOut?
    @ObservedObject private var offline = OfflineState.shared

    func body(content: Content) -> some View {
        content.task(id: "\(familyId)|\(refresh)|\(offline.recoveryVersion)") {
            while !Task.isCancelled {
                switch await boundedRead(OfflinePolicy.readDeadline, { [repo, familyId] in try await repo.api.familyKeyChange(familyId) }) {
                case .loaded(let answer): state = answer
                case .failed: break
                case .cancelled: return
                }
                guard WORKING.contains(state?.attempt?.status ?? "") else { return }
                try? await Task.sleep(nanoseconds: UInt64(FamilyKeyChange.pollSeconds * 1_000_000_000))
            }
        }
    }
}

private struct Announced: View {
    let text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(.subheadline.weight(.medium))
            .accessibilityAddTraits(.updatesFrequently)
    }
}

/// SwiftUI drops a sheet asked for while another is up and leaves its flag on, so asking again has
/// to turn the flag off first.
private func presentAgain(_ show: @escaping (Bool) -> Void) {
    show(false)
    DispatchQueue.main.async { show(true) }
}

/// One strip under the header with its one action, like `UpdateRequiredOfflineBanner`.
private struct KeyBanner: View {
    let text: String
    let action: String
    let id: String
    let onTap: () -> Void

    var body: some View {
        HStack(spacing: 10) {
            Text(text)
                .font(.caption.weight(.medium))
                .accessibilityAddTraits(.updatesFrequently)
            Spacer(minLength: 8)
            Button(action, action: onTap)
                .font(.caption.weight(.semibold))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 16)
        .padding(.vertical, 6)
        .background(toneTint(.OCHRE))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(id)
    }
}

/// On every screen: the keys changed and only the password opens the new ones, or this phone's new
/// recovery phrase waits to be saved. TWIN: web `FamilyKeyChangeBanner` ↔ Android `FamilyKeyBanners`.
struct FamilyKeyBanners: View {
    let repo: DossierMDRepository
    let session: Session
    let onSecurity: Bool
    let openSecurity: () -> Void
    @ObservedObject private var prompt = VaultUnlockPrompt.shared
    @ObservedObject private var change = FamilyKeyChange.shared

    var body: some View {
        VStack(spacing: 0) {
            // A family that waits, or whose copy didn't open, has its own page (FamilyKeyGate.swift).
            if let family = prompt.familyId, prompt.blockOf(family) == nil {
                KeyBanner(text: KeyChangeCopy.PROMPT_BANNER, action: KeyChangeCopy.PROMPT_BANNER_ACTION,
                          id: "keys.prompt.banner") { presentAgain { $0 ? prompt.show() : prompt.later() } }
            }
            if change.pending?.done == true, !onSecurity {
                KeyBanner(text: KeyChangeCopy.PHRASE_READY, action: KeyChangeCopy.OFFER_ACTION,
                          id: "keys.phrase.banner", onTap: openSecurity)
            }
        }
        .sheet(isPresented: Binding(get: { prompt.open }, set: { if !$0 { prompt.later() } })) {
            VaultUnlockSheet(repo: repo, email: session.me.email)
        }
    }
}

/// The password opens the family's new keys on this phone. The session, the offline copy and the
/// entries waiting to be sent all stay, whatever the outcome. TWIN: Android `VaultUnlockDialog`.
struct VaultUnlockSheet: View {
    let repo: DossierMDRepository
    let email: String
    @ObservedObject private var prompt = VaultUnlockPrompt.shared
    @UntilLock private var password = ""
    @UntilLock private var secretKey = ""
    @State private var busy = false
    @State private var error: String?
    /// Until this answers the field shows anyway, optional.
    @State private var vaultKeys: LoadState<VaultKeysOut> = .loading

    private var hasSecretKey: Bool? { vaultKeys.value?.has_secret_key }
    private var typedSecretKey: String? {
        let typed = secretKey.trimmingCharacters(in: .whitespacesAndNewlines)
        return typed.isEmpty ? nil : typed
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        MutedText(KeyChangeCopy.PROMPT_BODY)
                        SecureInput(KeyChangeCopy.PROMPT_PASSWORD, text: $password).disabled(busy)
                        if hasSecretKey != false {
                            Field(KeyChangeCopy.PROMPT_SECRET_KEY, text: $secretKey)
                                .autocorrectionDisabled()
                                .textInputAutocapitalization(.characters)
                                .disabled(busy)
                        }
                        if let error { WriteErrorText(message: error) }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(KeyChangeCopy.PROMPT_TITLE)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(KeyChangeCopy.PROMPT_LATER) { prompt.later() }.disabled(busy)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(KeyChangeCopy.PROMPT_ACTION, action: submit)
                        .fontWeight(.semibold)
                        .disabled(busy || password.isEmpty || (hasSecretKey == true && typedSecretKey == nil))
                }
            }
        }
        .accessibilityIdentifier("keys.prompt")
        .interactiveDismissDisabled(busy)
        .presentationDetents([.medium, .large])
        .loadTask(id: prompt.familyId ?? "", into: $vaultKeys) { try await repo.api.vaultKeys() }
        .onDisappear { password = ""; secretKey = "" }
    }

    private func submit() {
        guard !busy, let familyId = prompt.familyId else { return }
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                let opened = try await repo.unlockVaultInPlace(
                    familyId: familyId, email: email, password: password, secretKey: typedSecretKey)
                if !opened {
                    switch prompt.blockOf(familyId) {
                    case .unreadable: error = FamilyKeyGateCopy.UNREADABLE_TITLE
                    case .waiting: error = FamilyKeyGateCopy.WAITING_STILL
                    case nil: error = KeyChangeCopy.PROMPT_NO_COPY
                    }
                }
            } catch is CancellationError {
            } catch {
                self.error = vaultUnlockFailure(error)
            }
        }
    }
}

func vaultUnlockFailure(_ error: Error) -> String {
    if isWrongPassword(error) { return KeyChangeCopy.PROMPT_WRONG }
    if error is VaultPinError || error is VaultCustody.DeviceClockWrongError { return error.localizedDescription }
    guard error is ApiError || error is URLError else { return KeyChangeCopy.PROMPT_FAILED }
    return authErrorMessage(error) ?? friendlyWriteError(error, KeyChangeCopy.PROMPT_FAILED)
}

/// `OpaqueAccount.wrongPasswordError`, or the server's own words for it.
func isWrongPassword(_ error: Error) -> Bool {
    (error as? ApiError)?.status == 400 && reauthRefusalMessage(error) == "That password didn't match."
}

/// Beside the family's logins: somebody who held the keys has left.
struct FamilyKeyChangeOffer: View {
    let repo: DossierMDRepository
    let session: Session
    let refresh: String
    let onOpenSecurity: () -> Void
    @State private var state: FamilyKeyChangeOut?

    var body: some View {
        if offersKeyChange(session) {
            VStack(alignment: .leading, spacing: 8) {
                if state?.recommended == true {
                    Announced(KeyChangeCopy.RECOMMENDED)
                    Button(KeyChangeCopy.OFFER_ACTION, action: onOpenSecurity)
                }
            }
            .followsKeyChange(repo, session.activeFamilyId, refresh: refresh, into: $state)
            .id(session.activeFamilyId)
        }
    }
}

/// An owner changes the family's keys (`FamilyKeyChange`), usually after somebody left.
/// TWIN: web components/FamilyKeyChangeCard.tsx ↔ Android ui/FamilyKeyChangeCard.kt.
struct FamilyKeyChangeCard: View {
    let repo: DossierMDRepository
    let session: Session
    var onPhraseSaved: () -> Void = {}
    @ObservedObject private var change = FamilyKeyChange.shared

    var body: some View {
        let pending = change.pending
        if let pending, pending.familyId != session.activeFamilyId {
            // Before anything about THIS family: the only copy of the other one's phrase is on this phone.
            SectionCard(KeyChangeCopy.TITLE) {
                let name = session.me.units.first { $0.id == pending.familyId }?.name ?? "another family"
                Announced("The keys of \(name) are being changed. Switch back to it for its new recovery phrase.")
            }
        } else if pending != nil || offersKeyChange(session) {
            OwnFamilyKeyChange(repo: repo, session: session, onPhraseSaved: onPhraseSaved)
        }
    }
}

private struct OwnFamilyKeyChange: View {
    let repo: DossierMDRepository
    let session: Session
    let onPhraseSaved: () -> Void
    @ObservedObject private var change = FamilyKeyChange.shared
    @ObservedObject private var offline = OfflineState.shared
    /// Without this answer the card is not offered at all.
    @State private var vaultKeys: LoadState<VaultKeysOut> = .loading
    @State private var state: FamilyKeyChangeOut?
    @State private var asked = 0
    @State private var open = false
    @State private var phraseOpen = false

    private var familyId: String { session.activeFamilyId }
    private var mine: FamilyKeyChange.Pending? { change.pending }
    private var ended: FamilyKeyChange.Ended? { change.ended.flatMap { $0.familyId == familyId ? $0 : nil } }
    /// Only a family whose keys live on its members' devices can change them here.
    private var heldHere: Bool { vaultKeys.value?.family_keys?.contains { $0.family_id == familyId } == true }
    private var working: Bool { mine.map { !$0.done } ?? WORKING.contains(state?.attempt?.status ?? "") }
    private var refresh: String {
        "\(asked)|\(mine?.attemptId ?? "")|\(mine?.done == true)|\(ended?.message ?? "")"
    }
    private var failure: String? {
        if let ended { return ended.message }
        guard let attempt = state?.attempt, attempt.status == "failed" else { return nil }
        return KeyChangeCopy.failure(attempt.error)
    }

    var body: some View {
        VStack(spacing: 0) {
            if mine != nil || heldHere { card }
        }
        .loadTask(id: familyId, into: $vaultKeys) { try await repo.api.vaultKeys() }
        .followsKeyChange(repo, familyId, refresh: refresh, into: $state)
        .sheet(isPresented: $open) {
            FamilyKeyChangeSheet(repo: repo, session: session) {
                open = false
                asked += 1
            }
        }
        .sheet(isPresented: $phraseOpen) {
            if let phrase = mine?.recoveryPhrase { NewFamilyPhraseSheet(phrase: phrase, note: KeyChangeCopy.unreadable(state?.attempt), onSaved: onPhraseSaved) }
        }
        .onChange(of: mine?.done == true, initial: true) { _, done in phraseOpen = done }
    }

    private var card: some View {
        SectionCard(KeyChangeCopy.TITLE) {
            if working {
                Announced(mine != nil ? KeyChangeCopy.RUNNING : KeyChangeCopy.RUNNING_ELSEWHERE)
            } else if mine != nil {
                Announced(KeyChangeCopy.DONE)
                Button { presentAgain { phraseOpen = $0 } } label: {
                    Text("Show new recovery phrase").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("keys.phrase")
            } else {
                MutedText(KeyChangeCopy.INTRO)
                if state?.recommended == true { Announced(KeyChangeCopy.RECOMMENDED) }
                if state?.attempt?.status == "done" {
                    MutedText("\(KeyChangeCopy.DONE) \(KeyChangeCopy.DONE_ELSEWHERE)")
                }
                if let note = KeyChangeCopy.unreadable(state?.attempt) { Announced(note) }
                if let failure { WriteErrorText(message: failure) }
                if offline.offline { MutedText("Connect to the internet to change the keys.") }
                Button { open = true } label: { Text(KeyChangeCopy.START).frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .disabled(offline.offline || state == nil)
                    .accessibilityIdentifier("keys.change")
            }
        }
    }
}

/// The family's new recovery phrase. This phone holds the only copy, so it closes only by hand.
private struct NewFamilyPhraseSheet: View {
    let phrase: String
    let note: String?
    let onSaved: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 10) {
                        Announced(KeyChangeCopy.DONE)
                        if let note { Announced(note) }
                        NewRecoveryPhrase(phrase: phrase)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Your new recovery phrase")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("I've saved it") { FamilyKeyChange.shared.forget(); onSaved() }.fontWeight(.semibold)
                }
            }
        }
        .interactiveDismissDisabled(true)
    }
}

private struct FamilyKeyChangeSheet: View {
    let repo: DossierMDRepository
    let session: Session
    let onClose: () -> Void
    /// An unknown status asks for a passkey only once the server does (`reauth.learn`).
    @State private var twofa: LoadState<TwoFAStatus> = .loading
    /// Until this answers the Secret Key field shows anyway, optional.
    @State private var vaultKeys: LoadState<VaultKeysOut> = .loading
    @StateObject private var reauth = ReauthPasskeyState()
    @UntilLock private var password = ""
    @UntilLock private var secretKey = ""
    @UntilLock private var code = ""
    @State private var busy = false
    @State private var error: String?

    /// Asked for once this sheet has gone: SwiftUI drops a sheet presented over another.
    @State private var opensPrompt = false

    private var hasSecretKey: Bool? { vaultKeys.value?.has_secret_key }
    private var typedSecretKey: String? {
        let typed = secretKey.trimmingCharacters(in: .whitespacesAndNewlines)
        return typed.isEmpty ? nil : typed
    }
    private var totpEnabled: Bool { twofa.value?.enabled == true }
    private var ready: Bool {
        !password.isEmpty
            && (!totpEnabled || !code.trimmingCharacters(in: .whitespaces).isEmpty)
            && (hasSecretKey != true || typedSecretKey != nil)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        Text(KeyChangeCopy.CONFIRM_BODY)
                        Text(KeyChangeCopy.EFFECTS_HEADING).fontWeight(.medium)
                        ForEach(KeyChangeCopy.EFFECTS, id: \.self) { MutedText("• \($0)") }
                        Group {
                            SecureInput("Current password", text: $password)
                            if hasSecretKey != false {
                                Field("Current Secret Key", text: $secretKey,
                                      placeholder: "DM3-XXXXXX-XXXXXX-XXXXXX-XXXXXX")
                                    .autocorrectionDisabled()
                                    .textInputAutocapitalization(.characters)
                            }
                            SecondFactorFields(totpEnabled: totpEnabled, code: $code, reauth: reauth)
                        }
                        .disabled(busy)
                        if let error { WriteErrorText(message: error) }
                        if busy { Announced(KeyChangeCopy.PREPARING) }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(KeyChangeCopy.CONFIRM_TITLE)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel", action: onClose).disabled(busy) }
                ToolbarItem(placement: .confirmationAction) {
                    Button(KeyChangeCopy.START, action: submit).fontWeight(.semibold).disabled(busy || !ready)
                }
            }
        }
        .accessibilityIdentifier("keys.change.dialog")
        .interactiveDismissDisabled(busy)
        .loadTask(id: session.activeFamilyId, into: $twofa) { try await repo.api.twofaStatus() }
        .loadTask(id: session.activeFamilyId, into: $vaultKeys) { try await repo.api.vaultKeys() }
        .reauthPasskeyUpFront(reauth, me: session.me, twoFactorEnabled: twofa.value?.enabled)
        .onDisappear {
            password = ""; secretKey = ""; code = ""
            if opensPrompt { VaultUnlockPrompt.shared.show() }
        }
    }

    private func submit() {
        guard !busy else { return }
        busy = true
        error = nil
        let familyId = session.activeFamilyId
        // Read once: a lock empties the fields while this runs.
        let (typedKey, password, code) = (typedSecretKey, password, code)
        Task {
            defer { busy = false }
            do {
                try await repo.requestFamilyKeyChange(
                    familyId: familyId, email: session.me.email, password: password, secretKey: typedKey
                ) { try await reauth.secondFactor(repo.api, familyId: familyId, totpCode: code) }
                onClose()
            } catch is CancellationError {
            } catch is FamilyKeyChange.OldKeysError {
                opensPrompt = true
                onClose()
            } catch {
                reauth.learn(error)
                self.error = keyChangeRequestFailure(error)
            }
        }
    }
}

func keyChangeRequestFailure(_ error: Error) -> String {
    if let refusal = error as? OpaqueAccount.Refusal { return refusal.message }
    if error is VaultPinError || error is VaultCustody.DeviceClockWrongError { return error.localizedDescription }
    return reauthRefusalMessage(error) ?? authErrorMessage(error)
        ?? friendlyWriteError(error, KeyChangeCopy.NOT_PREPARED)
}
