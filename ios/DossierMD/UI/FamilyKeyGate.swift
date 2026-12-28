import SwiftUI

/// Copy twins: web `components/FamilyKeyGate.tsx` ↔ Android `ui/FamilyKeyGate.kt`, pinned by
/// tests/fixtures/family_key_gate_v1.json.
enum FamilyKeyGateCopy {
    static let WAITING_TITLE = "Waiting for a family owner to share access"
    static let WAITING_BODY = "You're signed in, and your account is set up. The records for this family open once an owner or admin shares access with you. They can do that in DossierMD on the web, from Users, under Logins and invitations."
    static let WAITING_STILL = "Access hasn't been shared yet."
    static let CHECK_FAILED = "We couldn't check right now. Try again."
    static let CHECK_AGAIN = "Check again"
    static let UNREADABLE_TITLE = "This family's records can't be opened on this device"
    static let UNREADABLE_BODY = "The key that was saved for you didn't open. Your other families aren't affected. Try again with your password. If that doesn't help, ask an owner of this family to change its keys. If you're the only owner, reset your password with your recovery phrase."
    static let TRY_AGAIN = "Try again"
}

/// Pages that work without the family's records: the login's own account, help and support.
private let familyKeyOpenRoutes: Set<String> = [
    Dest.Settings.route, Dest.Security.route, Dest.SignInProtection.route,
    Dest.Audit.route, Dest.Help.route, Dest.Support.route,
]

/// Why the pages of `familyId` can only show load errors, or nil. Offline the saved copy still shows.
@MainActor
func familyKeyBlock(_ familyId: String) -> FamilyKeyBlock? {
    OfflineState.shared.offline ? nil : VaultUnlockPrompt.shared.blockOf(familyId)
}

@MainActor
func familyKeyGated(_ route: String, _ familyId: String) -> Bool {
    !familyKeyOpenRoutes.contains(parseRoute(route).0) && familyKeyBlock(familyId) != nil
}

/// Which person this login is was not read yet: a page would take the first person instead. No page
/// opens before that, so none is replaced with a draft in it.
@MainActor
func selfPending(_ route: String, _ session: Session) -> Bool {
    !familyKeyOpenRoutes.contains(parseRoute(route).0) && session.selfUnknown
}

let SELF_PENDING_TITLE = "Loading your records"

/// In place of a page while `selfPending`: the password, when the family's key needs it. Then the
/// shell reads the session again by itself; when that takes too long, or offline, it can be asked
/// for. TWIN: Android `SelfPendingPage`.
struct SelfPendingPage: View {
    let familyId: String
    let onRetry: () -> Void
    @ObservedObject private var prompt = VaultUnlockPrompt.shared
    @ObservedObject private var offlineState = OfflineState.shared
    @State private var tries = 0
    @State private var late = false

    private var asks: Bool { !offlineState.offline && prompt.needed(familyId) != nil }

    var body: some View {
        ScreenColumn(asks ? KeyChangeCopy.PROMPT_TITLE : SELF_PENDING_TITLE) {
            if asks {
                MutedText(KeyChangeCopy.PROMPT_BODY)
                Button(KeyChangeCopy.PROMPT_BANNER_ACTION) { prompt.show() }
                    .buttonStyle(.brandProminent)
                    .accessibilityIdentifier("keys.pending.password")
            } else if late || offlineState.offline {
                SectionReadError(message: readFailureMessage(ReadFailure(kind: .unavailable))) {
                    tries += 1
                    onRetry()
                }
            } else {
                ProgressView().accessibilityLabel(SELF_PENDING_TITLE)
            }
        }
        .task(id: "\(tries)|\(asks)") {
            late = false
            try? await Task.sleep(nanoseconds: UInt64(OfflinePolicy.readDeadline * 1_000_000_000))
            if !Task.isCancelled { late = true }
        }
        .focusDestinationGate()
    }
}

/// Ask the server why this phone lacks the current key for `familyId`, until it answers: a page's own
/// refusal doesn't say, so without this nothing would ask for the password, and a prompt whose own
/// key read failed would ask for one that opens nothing. TWIN: Android `checkMissingFamilyKeys`.
@MainActor
func checkMissingFamilyKeys(_ repo: DossierMDRepository, _ familyId: String) async {
    var wait = OfflinePolicy.recoveryRetryInitial
    let prompt = VaultUnlockPrompt.shared
    while !Task.isCancelled {
        let needed = prompt.needed(familyId) ?? (prompt.blockOf(familyId) == nil ? 1 : 0)
        if (VaultCustody.heldKeyEpoch(familyId) ?? 0) >= needed { return }
        // Until there is an answer each page keeps its own load error.
        let answer = await boundedRead { try await repo.checkFamilyKeys(familyId) }
        if case .loaded = answer { return }
        try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
        wait = min(wait * 2, OfflinePolicy.recoveryRetryMax)
    }
}

/// In place of a page of a family whose key this login doesn't hold: an owner still has to share it
/// (no password opens it), or the copy sealed to this login doesn't open. Asking again reads the
/// server's answer, then the password sheet opens when there is something to open.
struct FamilyKeyGate: View {
    let repo: DossierMDRepository
    let familyId: String
    let onOpenSettings: () -> Void
    @ObservedObject private var prompt = VaultUnlockPrompt.shared
    @State private var busy = false
    @State private var note = ""

    var body: some View {
        let unreadable = prompt.blockOf(familyId) == .unreadable
        ScreenColumn(unreadable ? FamilyKeyGateCopy.UNREADABLE_TITLE : FamilyKeyGateCopy.WAITING_TITLE) {
            MutedText(unreadable ? FamilyKeyGateCopy.UNREADABLE_BODY : FamilyKeyGateCopy.WAITING_BODY)
            HStack(spacing: 10) {
                Button(unreadable ? FamilyKeyGateCopy.TRY_AGAIN : FamilyKeyGateCopy.CHECK_AGAIN, action: check)
                    .buttonStyle(.brandProminent)
                    .disabled(busy)
                    .accessibilityIdentifier("keys.gate.check")
                Button(Dest.Settings.label, action: onOpenSettings)
                    .buttonStyle(.bordered)
            }
            if !note.isEmpty { Text(note).font(.subheadline) }
        }
        .focusDestinationGate()
        .id(familyId)
    }

    private func check() {
        busy = true
        note = ""
        Task {
            defer { busy = false }
            do {
                try await repo.checkFamilyKeys(familyId, asked: true)
                if prompt.blockOf(familyId) == .waiting { say(FamilyKeyGateCopy.WAITING_STILL) }
            } catch is CancellationError {
            } catch {
                say(FamilyKeyGateCopy.CHECK_FAILED)
            }
        }
    }

    private func say(_ text: String) {
        note = text
        announce(text)
    }
}
