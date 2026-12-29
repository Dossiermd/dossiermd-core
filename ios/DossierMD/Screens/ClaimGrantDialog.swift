import os
import SwiftUI

/// TWIN: web lib/invites.ts ↔ Android ClaimGrantDialog.kt.
let PERSON_RESERVED_COPY =
    "This person kept a private journal under their previous login, so only that login can be linked to them again."

// TWIN: Android ui/ClaimGrantDialog.kt ↔ web ClaimGrantDialog.tsx / lib/invites.ts.
func claimGrantEligible(_ m: MembershipOut, issuerId: String, memberId: String) -> Bool {
    m.user_id != issuerId && m.email_status == "verified" && m.pending_role == nil &&
        ["owner", "admin", "member"].contains(m.role) && m.member_id != memberId
}
func claimPermissionError(_ failure: Error, mint: Bool = false) -> String {
    // A quota refusal (a claim takes a login seat) keeps its fixed copy.
    // TWIN: web lib/invites.ts ↔ Android ClaimGrantDialog.kt.
    if let quota = quotaRefusalOf(failure) { return quota }
    let http = failure as? ApiError
    let detail = http?.detail ?? ""
    let object = http?.structuredDetail
    let reason = object?["code"] as? String ?? String(detail.split(separator: ":", maxSplits: 1).first ?? "")
    let message = object?["message"] as? String ?? detail
    switch reason {
    case "claim_unavailable": return "This claim permission is missing or no longer available. Ask a family owner or admin for a new code."
    case "person_has_login", "person_already_claimed": return "That person is already linked to another login."
    case "self_not_empty": return "Your current profile already has data of its own, so it can't be replaced automatically."
    case "person_reserved": return PERSON_RESERVED_COPY
    case "person_linked": return "This person is linked to their record in a connected family, so they can't be claimed here."
    case "claim_limit": return "Too many claim attempts. Try again in a minute."
    case "reauth_changed", "reauthentication_required": return "Your sign-in settings changed. Enter your password and code again."
    default: break
    }
    if http?.status == 404 { return "This person is no longer available." }
    if http?.status == 503 { return "Security checks are temporarily unavailable. Try again in 5 seconds." }
    if http?.status == 429 { return "Too many security checks. Try again later." }
    if mint && reason == "password_required" { return "Enter your password to allow this claim." }
    // Security review: a passkey-only account confirms a claim permission with its passkey too.
    if mint && http?.status == 400 && reason == "passkey_required" { return PASSKEY_REQUIRED }
    if mint && http?.status == 400 && reason == "reauth_failed" { return RECENT_AUTH_FAILED }
    if mint && [400, 403].contains(http?.status ?? 0) {
        if message.localizedCaseInsensitiveContains("password") { return "That password didn't match." }
        if message.localizedCaseInsensitiveContains("two-factor") || message.localizedCaseInsensitiveContains("code") { return "Invalid code. Try again." }
    }
    if mint { return "Could not create a claim code. Try again." }
    return http == nil ? "We couldn't confirm whether your login was linked. Check this person before trying again." : "Could not complete the claim."
}

struct ClaimGrantDialog: View {
    @StateObject private var sharing = RecentAuthState(purpose: "sharing")
    @StateObject private var reauth = ReauthPasskeyState()
    let repo: DossierMDRepository
    let session: Session
    let familyId: String
    let memberId: String
    let onDismiss: () -> Void
    @State private var factorInFlight = true
    @State private var rosterInFlight = true
    @State private var roster: LoadState<[MembershipOut]> = .loading
    @State private var factor: LoadState<TwoFAStatus> = .loading
    @State private var refresh = 0
    @State private var retrySeconds = 0.0
    @State private var login = ""
    @UntilLock private var password = ""
    @StateObject private var ownerCode = SigninLinkState()
    @UntilLock private var code = ""
    @State private var result: ClaimGrantOut?
    @State private var recipient = ""
    @State private var cancelling = false
    @State private var busy = false
    @State private var active = true
    @State private var message: String?
    private var candidates: [MembershipOut] { (roster.value ?? []).filter { claimGrantEligible($0, issuerId: session.me.id, memberId: memberId) } }
    private var ready: Bool { !factorInFlight && !rosterInFlight && roster.value != nil && roster.error == nil && factor.value != nil && factor.error == nil }
    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        MutedText("Choose the login that belongs to this person. They will use a one-time code to link their login to this record. You cannot authorize your own claim.")
                        if let result {
                            Text("Share this code only with \(recipient). It expires in 24 hours and works once. This permission does not verify anyone's medical identity.")
                            Text("Claim code")
                            Text(result.token)
                            Button("Copy claim code") {
                                copyShareText(result.token, sensitive: true)
                                message = UIPasteboard.general.string == result.token ? "Claim code copied." : "Could not copy the code. Try again."
                            }
                            MutedText("This code is shown only once. If you lose it, cancel unused permissions and create a new code.")
                        } else {
                            if roster.error != nil { MutedText("Couldn't load logins. Try again."); Button("Try again") { refresh += 1 } }
                            else if roster.value != nil && candidates.isEmpty { MutedText("There is no other verified login that can claim this person. Invite them to this family and confirm their access first.") }
                            Picker("Login", selection: $login) {
                                Text("Choose a login").tag("")
                                ForEach(candidates) { m in Text("\(m.display_name) (\(m.email))").tag(m.user_id) }
                            }.disabled(busy)
                            SecureInput("Your password", text: $password).disabled(busy)
                            ReauthPasskeyNote(reauth: reauth)
                            SigninCodeEntry(repo: repo, state: ownerCode, email: session.me.email, disabled: busy)
                            if factor.error != nil { MutedText("Couldn't check two-factor authentication. Try again."); Button("Try again") { refresh += 1 } }
                            else if factorInFlight || factor.value == nil { MutedText("Checking two-factor authentication…") }
                            else if factor.value?.enabled == true {
                                Field("Authentication code", text: $code).disabled(busy)
                                MutedText("Use an authenticator code or an unused recovery code.")
                            }
                            Button(busy && !cancelling ? "Creating claim code…" : "Create claim code", action: create)
                                .disabled(busy || ownerCode.busy || (retrySeconds > 0 && !ownerCode.hasGrant) || !ready || !candidates.contains { $0.user_id == login } || password.isEmpty || (factor.value?.enabled == true && code.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty))
                        }
                        if cancelling {
                            Text("Cancel all unused claim codes for this person?")
                            Button(busy ? "Cancelling permissions…" : "Cancel permissions", action: revoke).disabled(busy || retrySeconds > 0)
                        } else { Button("Cancel claim permissions") { cancelling = true }.disabled(busy) }
                        if let message { Text(message) }
                    }.padding(16)
                }
            }
            .navigationTitle("Allow a login to claim this person").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close") { ownerCode.clear(); onDismiss() }.disabled(busy) } }
        }
        .interactiveDismissDisabled(busy)
        .task(id: retrySeconds) {
            if retrySeconds > 0 { try? await Task.sleep(for: .seconds(retrySeconds)); if !Task.isCancelled { retrySeconds = 0 } }
        }
        .loadTask(id: "\(familyId)|\(session.me.id)|\(refresh)", into: $roster, inFlight: $rosterInFlight) { try await repo.api.memberships(familyId) }
        .loadTask(id: "\(session.me.id)|\(refresh)", into: $factor, inFlight: $factorInFlight) { try await repo.api.twofaStatus() }
        .reauthPasskeyUpFront(reauth, me: session.me, twoFactorEnabled: factor.value?.enabled)
        .onDisappear { ownerCode.clear(); active = false; password = ""; code = ""; result = nil }
        .sharingAuthHost(sharing, repo: repo, familyId: familyId)
        .presentationDetents([.medium, .large])
    }
    private func create() {
        guard !busy, !ownerCode.busy, retrySeconds <= 0 || ownerCode.hasGrant, ready, let claimant = candidates.first(where: { $0.user_id == login }), !password.isEmpty,
              factor.value?.enabled != true || !code.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        let trimmed = code.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = ClaimGrantCreate(claimant_user_id: login, current_password: password, totp_code: trimmed.isEmpty ? nil : trimmed)
        busy = true; message = nil; recipient = claimant.email
        Task {
            // A passkey still owed keeps what was typed: the next Create adds the passkey.
            var retain = false
            defer { if !retain { password = ""; code = "" }; busy = false }
            do {
                // With no sharing receipt the server asks for one before it looks at the password, so a
                // mailed code waits for the send that counts. TWIN: web/Android ClaimGrantDialog.
                let grant = try await reauth.send(repo.api, familyId: familyId) { proof in
                    var sending = request
                    sending.passkey_handle = proof?.handle
                    sending.passkey_assertion = proof?.assertion
                    let admitted = OSAllocatedUnfairLock(initialState: true)
                    let again = sending
                    return try await ownerCode.perform(repo, sending) { body in
                        try await sharing.runSharing(repo) { stepUp in
                            if stepUp == nil, body.attempt_grant != nil {
                                var asking = again
                                asking.current_password = ""
                                return try await repo.api.createClaimGrant(familyId, memberId, asking, stepUpToken: nil)
                            }
                            let first = admitted.withLock { (unspent: inout Bool) -> Bool in defer { unspent = false }; return unspent }
                            return try await repo.api.createClaimGrant(familyId, memberId, first ? body : again, stepUpToken: stepUp)
                        }
                    }
                }
                if active { result = grant }
            } catch is CancellationError { return
            } catch let refusal as ReauthPasskeyRefusal { retain = true; if active { message = refusal.message }
            } catch { retain = isPasskeyRequired(error); if active { retrySeconds = max(0, (error as? ApiError)?.retryAfterSeconds ?? 0); message = (error as? LocalWriteRefusal)?.message ?? claimPermissionError(error, mint: true); if [400, 403, 409].contains((error as? ApiError)?.status ?? 0) { refresh += 1 } } }
        }
    }
    private func revoke() {
        guard !busy, retrySeconds <= 0 else { return }
        busy = true; message = nil
        Task {
            defer { busy = false; password = ""; code = "" }
            do {
                try await boundedFormWrite { try await repo.api.revokeClaimGrants(familyId, memberId) }
                if active { result = nil; cancelling = false; message = "Unused claim codes have been cancelled." }
            } catch is CancellationError { return
            } catch { if active { retrySeconds = max(0, (error as? ApiError)?.retryAfterSeconds ?? 0); message = "Could not cancel claim permissions. Try again." } }
        }
    }
}


// TWIN: web lib/invites.ts ↔ Android ClaimGrantDialog.kt.
func personDepartureMessage(_ body: String) -> String? {
    let root = (try? JSONSerialization.jsonObject(with: Data(body.utf8))) as? [String: Any]
    let detail = root?["detail"]
    let reason = (detail as? [String: Any])?["code"] as? String ?? (detail as? String)?.components(separatedBy: ":").first
    return reason == "person_has_login"
        ? "This person has their own login. They can leave this family from Settings → Families and choose what stays."
        : serverDetail(body)
}
