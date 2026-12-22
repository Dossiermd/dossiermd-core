import SwiftUI

// Port of Android ui/EmailInSettings.kt — Settings → "Email in": the login's own forwarding
// address and trusted senders. Web twin: components/settings/EmailInCard.tsx. Copy is verbatim
// from the Email-in Contract. Owned management remains available when receiving is off.
struct EmailInSettings: View {
    let repo: DossierMDRepository
    let session: Session
    /// nil hides "How to forward" (the onboarding step shows the card inline and cannot navigate).
    var onOpenHelp: (() -> Void)? = nil
    var onOpenInbox: (() -> Void)? = nil
    var focusOnOpen = false

    var body: some View {
        let owner = repo.tokens.refreshOwner()?.generation
        // /me settings belong to the caller, not the selected person or family. Reset every
        // draft, receipt and toast on account/sign-in or availability changes.
        let scope = "\(ObjectIdentifier(repo))|\(owner ?? -1)|\(session.me.id)|\(session.activeFamilyId)|\(session.role)|\(session.flag("email_in"))"
        if canEdit(session) {
            EmailInSettingsContent(repo: repo, session: session, owner: owner, onOpenHelp: onOpenHelp, onOpenInbox: onOpenInbox, focusOnOpen: focusOnOpen)
                .id(scope)
        }
    }
}

private struct EmailInSettingsContent: View {
    let repo: DossierMDRepository
    let session: Session
    let owner: Int?
    let onOpenHelp: (() -> Void)?
    let onOpenInbox: (() -> Void)?
    let focusOnOpen: Bool
    @AccessibilityFocusState private var headingFocused: Bool

    @ObservedObject private var offline = OfflineState.shared
    @State private var refresh = 0
    @State private var address: LoadState<InboundAddressOut> = .loading
    @State private var senders: LoadState<[TrustedSenderOut]> = .loading
    @State private var newSender = ""
    @State private var busy = false
    @State private var visible = false
    @State private var error: String?
    @State private var toast: String?
    @State private var confirmRotate = false
    @State private var confirmOff = false
    @State private var rotateBody: InboundAddressAction?
    @State private var accepted: InboundProcessorConsent?
    @State private var dismissed = false
    @State private var previousId: String?
    @State private var addressRevision = 0

    private var policy: InboundProcessorPolicyOut? { address.value?.processor_policy }
    private var policyKey: String { "\(policy?.version ?? "")|\(policy?.fingerprint ?? "")" }
    private var setupAvailable: Bool {
        session.flag("email_in") && canSubmitProcessorConsent(version: policy?.version, fingerprint: policy?.fingerprint,
            setupAvailable: address.value?.setup_available == true, agreed: true, busy: false)
    }
    private var enabled: Bool {
        setupAvailable && address.value?.enabled == true && address.value?.consent_current == true
            && address.value?.consent_required == false && address.value?.address_id != nil
    }
    private var agreed: Bool {
        accepted != nil && accepted?.version == policy?.version && accepted?.fingerprint == policy?.fingerprint
    }
    private var enableBody: InboundAddressAction? {
        processorConsentAction(action: "enable", version: accepted?.version, fingerprint: accepted?.fingerprint,
            previousAddressId: nil, setupAvailable: setupAvailable, agreed: agreed, busy: busy)
    }

    var body: some View {
        ScrollViewReader { proxy in
        VStack(alignment: .leading, spacing: 12) {
            SectionCard {
                Text("Email in").font(.headline).accessibilityAddTraits(.isHeader)
                    .accessibilityFocused($headingFocused).id("email-in")
                MutedText(
                    "Forward results, letters and appointment emails to your own address and " +
                        "they'll wait in your Inbox for you to file."
                )
                switch address {
                case .loading:
                    ProgressView().controlSize(.small)
                case .failed:
                    // A failed read never offers Turn on as if the address were disabled.
                    MutedText("Couldn't load — pull again later.")
                    Button("Retry") { retryRead { refresh += 1 } }
                        .disabled(busy)
                case .loaded(let a):
                    if let disclosure = policy?.disclosure, !disclosure.isEmpty { MutedText(disclosure) }
                    if a.attachments_scanned == false { MutedText(attachmentsUnscannedNote) }
                    if let link = (policy?.privacy_url).flatMap(safeAuthorizeUrl), let url = URL(string: link) { Link("Email-processing policy", destination: url) }
                    if !setupAvailable {
                        MutedText(EMAIL_IN_UNAVAILABLE_NOTE)
                        Button("Retry") { retryRead { refresh += 1 } }.disabled(busy)
                    } else if !enabled {
                        MutedText(a.address_id != nil ? EMAIL_IN_PAUSED_NOTE : EMAIL_IN_SETUP_OFF_NOTE)
                        if dismissed {
                            Button("Review email-processing policy") { dismissed = false }
                        } else {
                            Toggle(isOn: Binding(get: { agreed }, set: { checked in
                                accepted = checked ? policy.map { InboundProcessorConsent(accepted: true, version: $0.version, fingerprint: $0.fingerprint) } : nil
                            })) {
                                Text(policy?.processor == "postmark" && policy?.processing_region == "us"
                                     ? EMAIL_IN_CONSENT_LABEL : EMAIL_IN_SELF_HOSTED_CONSENT_LABEL)
                            }
                            // ↔ Android EmailInSettings: one full-row, labelled checkbox.
                            .toggleStyle(CheckboxToggleStyle())
                            .disabled(busy)
                            Button { act(enableBody) } label: { Text(EMAIL_IN_ENABLE_LABEL).frame(maxWidth: .infinity) }
                                .buttonStyle(.borderedProminent)
                                .disabled(enableBody == nil)
                            Button(EMAIL_IN_NOT_NOW) { accepted = nil; dismissed = true }.disabled(busy)
                        }
                    } else {
                        if let previousId, previousId != a.address_id { MutedText(EMAIL_IN_FORWARDING_CHANGED_NOTE) }
                        if let value = a.address {
                            Text("Your address").font(.caption).foregroundStyle(Color.brandMutedFg)
                            Text(value).font(.system(.subheadline, design: .monospaced)).textSelection(.disabled)
                            Button { copyAddress(value) } label: { Text("Copy").frame(maxWidth: .infinity) }
                                .buttonStyle(.borderedProminent)
                                .accessibilityLabel("Copy Your address")
                                .disabled(busy)
                        }
                        Button {
                            rotateBody = processorConsentAction(action: "rotate", version: policy?.version, fingerprint: policy?.fingerprint,
                                previousAddressId: a.address_id, setupAvailable: setupAvailable, agreed: true, busy: busy)
                            confirmRotate = rotateBody != nil
                        } label: { Text("Get a new address").frame(maxWidth: .infinity) }
                            .buttonStyle(.bordered)
                            .disabled(busy)
                    }
                    if a.address_id != nil {
                        Button(role: .destructive) { confirmOff = true } label: { Text("Turn off").frame(maxWidth: .infinity) }
                            .buttonStyle(.bordered).disabled(busy)
                    }
                    MutedText("Add #private to the subject to keep an email private — we won't read it.")
                }
                if let onOpenHelp {
                    Button("How to forward", action: onOpenHelp)
                        .buttonStyle(.borderless)
                        .disabled(busy)
                }
                if let onOpenInbox { Button("Open Inbox", action: onOpenInbox).buttonStyle(.borderless) }
                if let error {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
            }
            trustedSendersCard
        }
        .task(id: "\(refresh)|\(offline.recoveryVersion)") {
            let revision = addressRevision
            guard currentSession else { return }
            let result = await boundedRead(OfflinePolicy.readDeadline, { [repo] in try await repo.api.inboundAddress() })
            guard currentSession, revision == addressRevision, !Task.isCancelled else { return }
            switch result {
            case .loaded(let value): address = .loaded(value)
            case .failed(let failure): address = .failed(friendlyError(failure))
            case .cancelled: break
            }
        }
        .onChange(of: policyKey) { _, _ in
            accepted = nil
            dismissed = false
            rotateBody = nil
            confirmRotate = false
        }
        .onChange(of: address.value != nil) { loaded in
            if focusOnOpen && loaded { proxy.scrollTo("email-in", anchor: .top); headingFocused = true }
        }
        }
        .onAppear { visible = true }
        .onDisappear {
            visible = false
            toast = nil
        }
        .confirmDialog(
            "Get a new address?",
            isPresented: $confirmRotate,
            message: "Your current address will stop working straight away.",
            confirmLabel: "Get a new address",
            isDestructive: false
        ) { act(rotateBody) }
        .confirmDialog(
            "Turn off email in?",
            isPresented: $confirmOff,
            message: "Emails sent to your address will be ignored until you turn it back on.",
            confirmLabel: "Turn off"
        ) { act(InboundAddressAction(action: "disable")) }
        .toast(message: $toast)
    }

    private var trustedSendersCard: some View {
        SectionCard("Trusted senders") {
            MutedText(EMAIL_IN_SENDERS_NOTE)
            switch senders {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                MutedText("Couldn't load — pull again later.")
                Button("Retry") { retryRead { refresh += 1 } }
                    .disabled(busy)
            case .loaded(let list):
                ForEach(list) { s in
                    RowItem(
                        title: s.address,
                        subtitle: trustedSenderChip(origin: s.origin, confirmed: s.confirmed),
                        trailing: {
                            Button("Remove") { remove(s) }
                                .buttonStyle(.borderless)
                                .disabled(busy)
                                .accessibilityLabel("Remove \(s.address)")
                        }
                    )
                    MutedText(trustedSenderExplanation(origin: s.origin, confirmed: s.confirmed, address: s.address))
                }
            }
            if enabled {
                Field("Email address", text: $newSender, keyboard: .emailAddress)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .disabled(busy)
                Button {
                    addSender()
                } label: {
                    Text("Add").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy || newSender.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .loadTask(id: refresh, into: $senders) {
            guard let owner, repo.tokens.refreshOwner()?.generation == owner else { throw CancellationError() }
            let result = try await repo.api.trustedSenders()
            guard repo.tokens.refreshOwner()?.generation == owner else { throw CancellationError() }
            return result
        }
    }

    @MainActor
    private func copyAddress(_ value: String) {
        guard visible, currentSession, !busy else { return }
        // ↔ Android ui/EmailInSettings.kt: the forwarding address is a capability.
        copyShareText(value, sensitive: true)
        toast = "Address copied"
    }

    /// enable | rotate | disable — the one POST behind all three address buttons.
    private func act(_ body: InboundAddressAction?) {
        guard let body, !busy, visible, currentSession else { return }
        previousId = address.value?.address_id
        addressRevision += 1 // a GET begun before this request cannot overwrite its outcome
        performWrite({ [repo] in _ = try await repo.api.updateInboundAddress(body) })
    }

    private func addSender() {
        let value = newSender.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard enabled, !value.isEmpty else { return }
        performWrite({ [repo] in
            try await repo.api.addTrustedSender(TrustedSenderCreate(address: value)).confirmed
        }, onSuccess: { confirmed in
            newSender = ""
            // ↔ web EmailInCard / Android EmailInSettings: a verified sign-in email is trusted at once.
            if visible { toast = confirmed ? "Added \(value)" : "Confirmation sent to \(value)" }
        })
    }

    private func remove(_ s: TrustedSenderOut) {
        let id = s.id
        performWrite({ [repo] in try await repo.api.removeTrustedSender(id) })
    }

    private var currentSession: Bool {
        owner != nil && repo.tokens.refreshOwner()?.generation == owner
    }

    /// Capture the sign-in at submit and guard duplicate taps synchronously. Same-account
    /// writes settle even if Settings is temporarily hidden, so returning never leaves it busy.
    /// Reread after either outcome: a lost answer may commit.
    private func performWrite<T: Sendable>(
        _ operation: @escaping @Sendable () async throws -> T,
        onSuccess: @escaping @MainActor (T) -> Void = { _ in }
    ) {
        guard !busy, visible, currentSession, canEdit(session) else { return }
        let submittedOwner = repo.tokens.refreshOwner()?.generation
        busy = true
        error = nil
        Task { @MainActor in
            guard currentSession, repo.tokens.refreshOwner()?.generation == submittedOwner else { return }
            do {
                let result: T = try await boundedFormWrite { [repo] in
                    guard repo.tokens.refreshOwner()?.generation == submittedOwner else { throw CancellationError() }
                    return try await operation()
                }
                guard currentSession, repo.tokens.refreshOwner()?.generation == submittedOwner else { return }
                onSuccess(result)
            } catch {
                guard currentSession, repo.tokens.refreshOwner()?.generation == submittedOwner else { return }
                self.error = outcomeUnknown(error)
                    ? UNCONFIRMED_WRITE_MESSAGE : formWriteFailureMessage(error, "Couldn't save that.")
            }
            // These are effects too: an old completion must not invalidate the new account's
            // reads or clear its busy state. Every path above checks ownership before reaching here.
            busy = false
            accepted = nil
            rotateBody = nil
            confirmRotate = false
            address = .loading
            senders = .loading
            // A new read key cancels the pending GET, as do web EmailInCard's
            // resetQueries and Android EmailInSettings' addressRetry task.
            refresh += 1
        }
    }
}
