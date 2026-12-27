import Security
import SwiftUI

// TWIN: Android ui/SigninCodeState.kt / web lib/ownerAdmission.ts + useOwnerAdmission.ts. This authority is
// process-local: never Codable, Keychain, preferences, vault data or queued work.
struct SigninLinkOwner: Equatable {
    let email: String
    let stage: String
    let generation: Int
    let origin: String
}
struct SigninAttemptProof {
    let preauth_nonce: String
    let attempt_grant: String
    func applying<T: OwnerAdmissionRequest>(to body: T) -> T {
        var body = body
        body.preauth_nonce = preauth_nonce
        body.attempt_grant = attempt_grant
        return body
    }
}
protocol OwnerAdmissionRequest {
    var preauth_nonce: String? { get set }
    var attempt_grant: String? { get set }
}
extension LoginRequest: OwnerAdmissionRequest {}
extension OpaqueLoginStartIn: OwnerAdmissionRequest {}
extension ChangePasswordRequest: OwnerAdmissionRequest {}
extension ChangeEmailRequest: OwnerAdmissionRequest {}
extension TwoFAEnableRequest: OwnerAdmissionRequest {}
extension TwoFACodeRequest: OwnerAdmissionRequest {}
extension ApiTokenCreate: OwnerAdmissionRequest {}
extension RecoveryReissueRequest: OwnerAdmissionRequest {}
extension StepUpRequest: OwnerAdmissionRequest {}
extension CloseAccountRequest: OwnerAdmissionRequest {}
extension LeaveFamilyRequest: OwnerAdmissionRequest {}
extension FamilyEraseRequest: OwnerAdmissionRequest {}
extension ClaimGrantCreate: OwnerAdmissionRequest {}
extension MoveOutRequest: OwnerAdmissionRequest {}
extension MemberDeleteRequest: OwnerAdmissionRequest {}
extension ResetHoldCancelRequest: OwnerAdmissionRequest {}
extension PasskeyRegisterBeginRequest: OwnerAdmissionRequest {}

@MainActor final class SigninLinkState: ObservableObject {
    struct Exchange {
        let identity: UUID
        let owner: SigninLinkOwner
        let body: SigninLinkExchangeRequest
    }
    @Published var code = ""
    @Published var message: String?
    @Published private(set) var busy = false
    @Published private(set) var grant: String?
    let retries = AuthRetryState()
    private(set) var owner: SigninLinkOwner?
    private var identity = UUID()
    private var nonce: String?
    private var expiresAt: Double = 0
    // The signed challenge owns factor continuation. Keep only its receiving nonce
    // locally; the consumed primary grant is never resent as factor authority.
    private(set) var factorNonce: String?
    var hasGrant: Bool { grant != nil && expiresAt > Date().timeIntervalSince1970 }

    func bind(_ next: SigninLinkOwner) {
        guard owner != next else { return }
        clear(); owner = next
    }
    func clear() {
        identity = UUID(); nonce = nil; grant = nil; expiresAt = 0
        factorNonce = nil; code = ""; message = nil; busy = false; retries.clearAll()
    }
    private func randomNonce() -> String? {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else { return nil }
        return Data(bytes).base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
    func beginExchange() -> Exchange? {
        guard !busy, let owner, let code = AuthMessages.normalizeSigninCode(code),
              let freshNonce = randomNonce() else { return nil }
        nonce = freshNonce; grant = nil; factorNonce = nil; busy = true; message = nil
        return Exchange(identity: identity, owner: owner,
            body: SigninLinkExchangeRequest(preauth_nonce: freshNonce, stage: owner.stage, email: owner.email, code: code))
    }
    @discardableResult func accept(_ response: AttemptGrantOut, request: Exchange,
                                   currentOwner: SigninLinkOwner, now: Double = Date().timeIntervalSince1970) -> Bool {
        guard busy, identity == request.identity, owner == request.owner, currentOwner == request.owner,
              nonce == request.body.preauth_nonce else { return false }
        busy = false; code = ""; grant = response.attempt_grant
        expiresAt = now + Double(response.expires_in)
        message = "Sign-in code accepted. Enter your password to continue."
        return true
    }
    func takeProof(currentOwner: SigninLinkOwner, now: Double = Date().timeIntervalSince1970) -> SigninAttemptProof? {
        guard owner == currentOwner else { clear(); return nil }
        guard let grant else { return nil }
        guard expiresAt > now, let nonce else {
            self.grant = nil; self.nonce = nil; factorNonce = nil; return nil
        }
        let proof = SigninAttemptProof(preauth_nonce: nonce, attempt_grant: grant)
        self.grant = nil; code = ""; message = nil
        factorNonce = owner?.stage == "primary" ? nonce : nil
        return proof
    }
    func matches(_ repo: DossierMDRepository) -> Bool {
        owner?.generation == repo.tokens.displayGeneration() && owner?.origin == Network.baseURL.absoluteString
    }
    func takeProof(_ repo: DossierMDRepository) -> SigninAttemptProof? {
        guard let owner else { return nil }
        guard matches(repo) else { clear(); return nil }
        return takeProof(currentOwner: owner)
    }
    func canSubmit(_ retries: AuthRetryState, _ action: String) -> Bool {
        !busy && (hasGrant || retries.canRetry(action))
    }
    // Explicit typed call-site scope; no request interception and no automatic replay.
    // An app lock during the send retires the code, not the answer: the change may have happened, and
    // the answer may hold the only copy of a new recovery phrase.
    func perform<T: OwnerAdmissionRequest, R>(_ repo: DossierMDRepository, _ body: T,
        operation: (T) async throws -> R) async throws -> R {
        guard !busy else { throw CancellationError() }
        let request = takeProof(repo).map { $0.applying(to: body) } ?? body
        let revision = identity, generation = repo.tokens.displayGeneration(), origin = Network.baseURL
        let login = repo.tokens.formEpoch()
        func current() -> Bool {
            guard origin == Network.baseURL else { return false }
            let now = repo.tokens.displayGeneration()
            return now == generation ? identity == revision : repo.tokens.formEpoch() == login
        }
        busy = true
        defer { if identity == revision { busy = false; nonce = nil; factorNonce = nil } }
        let result: R
        do { result = try await operation(request) }
        catch {
            guard current() else { throw CancellationError() }
            throw error
        }
        guard current(), !Task.isCancelled else { throw CancellationError() }
        return result
    }
    func request(_ repo: DossierMDRepository, email: String?, stage: String, exchange: Bool) async {
        guard !busy, retries.canRetry(exchange ? "exchange" : "request") else { return }
        let revision = identity, generation = repo.tokens.displayGeneration(), origin = Network.baseURL
        busy = true; message = nil
        var requestIdentity = identity
        let action = exchange ? "exchange" : "request"
        do {
            let address: String
            if let email { address = email.trimmingCharacters(in: .whitespacesAndNewlines) }
            else { address = try await boundedFormWrite { try await repo.rawApi.me().email } }
            guard identity == revision, generation == repo.tokens.displayGeneration(), origin == Network.baseURL else { return }
            // Preserve the typed code when resolving the signed-in account for the first time.
            let entered = code
            bind(SigninLinkOwner(email: address, stage: stage, generation: generation, origin: origin.absoluteString))
            requestIdentity = identity
            code = entered; busy = false
            if exchange {
                guard let request = beginExchange() else { message = "Enter the complete sign-in code from your email."; return }
                let response = try await boundedFormWrite { try await repo.exchangeSigninLink(request.body) }
                guard matches(repo) else { clear(); return }
                guard accept(response, request: request, currentOwner: request.owner) else { return }
            } else {
                let current = identity; busy = true
                try await boundedFormWrite { try await repo.requestSigninLink(address) }
                guard identity == current, matches(repo) else { return }
                busy = false; message = EMAIL_LINK_REQUESTED
            }
            retries.clear(action)
        } catch {
            guard generation == repo.tokens.displayGeneration(), origin == Network.baseURL else { clear(); return }
            // A cancelled sheet's late failure must not repopulate its state.
            guard busy, identity == requestIdentity else { return }
            busy = false; retries.record(action, error)
            message = authErrorMessage(error) ?? "Couldn't use the sign-in code. Try again."
        }
    }
}

/// One code-entry UI for login and every signed-in credential dialog. Factor fields
/// remain owned by those dialogs; an inbox code can never become a factor code.
/// The parent owns dismissal cleanup: this subtree can disappear between dialog steps.
struct SigninCodeEntry: View {
    let repo: DossierMDRepository
    @ObservedObject var state: SigninLinkState
    var email: String? = nil
    var stage = "reauth"
    var disabled = false
    var body: some View {
        AuthRetryScope(state: state.retries) {
            VStack(alignment: .leading, spacing: 8) {
                Button("Email me a sign-in link") { Task { await state.request(repo, email: email, stage: stage, exchange: false) } }
                    .disabled(disabled || state.busy || email?.isEmpty == true || !state.retries.canRetry("request"))
                Text(EMAIL_ALTERNATIVE).font(.footnote)
                Field("Enter sign-in code", text: $state.code)
                    .textInputAutocapitalization(.characters).autocorrectionDisabled()
                    .accessibilityLabel("Enter sign-in code").disabled(disabled || state.busy)
                Button("Continue") { Task { await state.request(repo, email: email, stage: stage, exchange: true) } }
                    .disabled(disabled || state.busy || AuthMessages.normalizeSigninCode(state.code) == nil || !state.retries.canRetry("exchange"))
                if state.busy || state.hasGrant || !state.code.isEmpty {
                    Button("Cancel sign-in code") { state.clear() }.disabled(disabled)
                }
                AuthRetryNotice(state: state.retries, action: "request")
                AuthRetryNotice(state: state.retries, action: "exchange")
                if let message = state.message { MutedText(message) }
            }
        }
        .onChange(of: email) { _, _ in state.clear() }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.sessionBoundaryChanged)) { notification in
            if (notification.object as? TokenStore) === repo.tokens { state.clear() }
        }
    }
}

struct SigninLinkScope<Content: View>: View {
    @ObservedObject var state: SigninLinkState
    @ViewBuilder let content: () -> Content
    var body: some View { content() }
}
