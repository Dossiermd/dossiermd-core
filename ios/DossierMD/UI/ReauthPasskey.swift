import Foundation
import SwiftUI

/// One passkey assertion for an inline re-auth body (`passkey_handle` + `passkey_assertion`).
/// Single use: begin a new ceremony per attempt. Never stored, queued or logged.
/// TWIN: Android ui/ReauthPasskey.kt.
struct ReauthPasskeyProof: CustomStringConvertible {
    let handle: String
    let assertion: [String: JSONValue]
    var description: String { "ReauthPasskeyProof([redacted])" }
}

/// A refusal raised before anything was sent: the ceremony could not start, was cancelled, or the
/// device has no passkeys. Its message is the copy to show.
struct ReauthPasskeyRefusal: LocalizedError, Equatable {
    let message: String
    var errorDescription: String? { message }
}

/// True for the server's 400 `passkey_required`: a passkey-only account must present
/// its passkey with the password.
func isPasskeyRequired(_ error: Error) -> Bool {
    guard let api = error as? ApiError, api.status == 400 else { return false }
    return api.structuredDetail?["code"] as? String == "passkey_required"
}

/// Runs the `reauth` ceremony (POST /auth/step-up/passkey/begin, then the platform prompt).
@MainActor func reauthPasskeyProof(_ api: ApiService, familyId: String, passkeys: StepUpPasskeys) async throws -> ReauthPasskeyProof {
    let begin: StepUpPasskeyBeginOut
    do {
        begin = try await api.stepUpPasskeyBegin(StepUpPasskeyBeginRequest(family_id: familyId, purpose: "reauth"))
    } catch is CancellationError {
        throw CancellationError()
    } catch {
        throw ReauthPasskeyRefusal(message: RECENT_AUTH_FAILED)
    }
    let raw = try JSONEncoder().encode(begin.options)
    let options = (try JSONSerialization.jsonObject(with: raw)) as? [String: Any] ?? [:]
    let result: [String: Any]?
    do {
        result = try await passkeys.assertion(options)
    } catch is StepUpPasskeysUnavailable {
        throw ReauthPasskeyRefusal(message: PASSKEY_FACTOR_UNAVAILABLE)
    }
    guard let result else { throw ReauthPasskeyRefusal(message: PASSKEY_FACTOR_CANCELLED) }
    let assertion = try JSONDecoder().decode([String: JSONValue].self, from: JSONSerialization.data(withJSONObject: result))
    return ReauthPasskeyProof(handle: begin.handle, assertion: assertion)
}

/// Shown under the password when the passkey will be asked for too.
/// TWIN: web components/ReauthFields.tsx `REAUTH_PASSKEY_NOTE` ↔ Android ui/ReauthPasskey.kt.
let REAUTH_PASSKEY_NOTE = "You'll also confirm with your passkey."

/// Whether a re-auth form knows before it sends that the passkey is needed: an account with a
/// passkey (`/me.mfa_enrolled`), not the demo, whose authenticator app is known to be off. A nil
/// 2FA status (not loaded yet, or failed) says nothing. TWIN: web lib/useReauthPasskey.ts
/// `useReauthPasskey` ↔ Android ui/ReauthPasskey.kt `passkeyNeededUpFront`.
func passkeyNeededUpFront(_ me: Me?, twoFactorEnabled: Bool?) -> Bool {
    guard let me else { return false }
    return me.mfa_enrolled == true && !me.is_demo && twoFactorEnabled == false
}

/// The ONE helper behind every password-confirmed form (the passkey-only accounts and the security-review
/// follow-up): leave, move-out, person delete, recovery-phrase reissue, family erase, account
/// close, claim permission and API-key creation. `needed` is known up front
/// (`passkeyNeededUpFront`, seeded by `reauthPasskeyUpFront`) or learnt: a 400 `passkey_required`
/// turns it on (the form shows `PASSKEY_REQUIRED` through `reauthFactorMessage`). While it is on,
/// the form shows `REAUTH_PASSKEY_NOTE` and every submit first runs the passkey ceremony and sends
/// the password with it. The ceremony runs before `call`, so wrap only the request in
/// `boundedFormWrite`. TWIN: Android ui/ReauthPasskey.kt ReauthPasskeyState.
@MainActor final class ReauthPasskeyState: ObservableObject {
    @Published private var learnt = false
    /// Set by `reauthPasskeyUpFront` from the form's `/me` and 2FA status.
    @Published var knownUpFront = false
    var needed: Bool { learnt || knownUpFront }
    private let passkeys: StepUpPasskeys

    init(passkeys: StepUpPasskeys? = nil) { self.passkeys = passkeys ?? StepUpPasskeys() }

    /// The enrolled second factor alone, for a change whose password an OPAQUE exchange on this
    /// device proves (strict mode, the Secret Key): that exchange proves the password, never the
    /// factor. `totpCode` when the authenticator app is on; a passkey proof when `needed`. Unlike
    /// `send` it serves a password-never-sent account, whose password never leaves the device.
    /// TWIN: web components/ReauthFields.tsx `useSecondFactor` ↔ Android ui/ReauthPasskey.kt
    /// `secondFactor`.
    func secondFactor(_ api: ApiService, familyId: String?, totpCode: String) async throws -> SecondFactor {
        let code = totpCode.trimmingCharacters(in: .whitespaces)
        var proof: ReauthPasskeyProof? = nil
        if needed {
            guard let familyId else { throw ReauthPasskeyRefusal(message: RECENT_AUTH_FAILED) }
            proof = try await reauthPasskeyProof(api, familyId: familyId, passkeys: passkeys)
        }
        return SecondFactor(totpCode: code.isEmpty ? nil : code, passkey: proof)
    }

    /// Notes a 400 `passkey_required`, so the next try runs the ceremony; true when it was one.
    @discardableResult func learn(_ error: Error) -> Bool {
        guard isPasskeyRequired(error) else { return false }
        learnt = true
        return true
    }

    /// `familyId` is any family of the caller (the begin route needs one; the assertion is
    /// account-level); only read once a ceremony is needed.
    func send<T>(_ api: ApiService, familyId: String?, _ call: (ReauthPasskeyProof?) async throws -> T) async throws -> T {
        // A password-never-sent account has no password DossierMD could check, and these forms send
        // one: refuse before the passkey prompt and before anything is sent (the copy to show is
        // the refusal's message, as for every other "nothing was sent" refusal here).
        if let refusal = zeroKnowledgePasswordRefusal() { throw ReauthPasskeyRefusal(message: refusal) }
        var proof: ReauthPasskeyProof? = nil
        if needed {
            guard let familyId else { throw ReauthPasskeyRefusal(message: RECENT_AUTH_FAILED) }
            proof = try await reauthPasskeyProof(api, familyId: familyId, passkeys: passkeys)
        }
        do {
            return try await call(proof)
        } catch {
            if isPasskeyRequired(error) { learnt = true }
            throw error
        }
    }
}

/// A second factor from `ReauthPasskeyState.secondFactor`: never stored, queued or logged.
/// TWIN: Android ui/ReauthPasskey.kt `SecondFactor`.
struct SecondFactor: CustomStringConvertible {
    let totpCode: String?
    let passkey: ReauthPasskeyProof?
    var description: String { "SecondFactor([redacted])" }

    /// `body` with these fields on it.
    func on(_ body: StrictTnoIn) -> StrictTnoIn {
        var out = body
        out.totp_code = totpCode
        out.passkey_handle = passkey?.handle
        out.passkey_assertion = passkey?.assertion
        return out
    }
}

/// The fields for `ReauthPasskeyState.secondFactor`: "Authentication code" when the authenticator
/// app is on, and the passkey line while the passkey will be asked for.
/// TWIN: web components/ReauthFields.tsx `SecondFactorFields` ↔ Android ui/ReauthPasskey.kt.
struct SecondFactorFields: View {
    let totpEnabled: Bool
    @Binding var code: String
    @ObservedObject var reauth: ReauthPasskeyState
    var body: some View {
        if totpEnabled {
            TextField("Authentication code", text: $code)
                .textContentType(.oneTimeCode)
                .keyboardType(.numberPad)
        }
        ReauthPasskeyNote(reauth: reauth)
    }
}

/// The line every re-auth form shows while the passkey will be asked for.
struct ReauthPasskeyNote: View {
    @ObservedObject var reauth: ReauthPasskeyState
    var body: some View {
        if reauth.needed { MutedText(REAUTH_PASSKEY_NOTE) }
    }
}

/// The signed-in `/me`, for the forms that hold the view model rather than a session.
@MainActor func signedInMe(_ vm: MainViewModel) -> Me? {
    if case .LoggedIn(let session) = vm.auth { return session.me }
    return nil
}

extension View {
    /// Seeds `reauth.knownUpFront` from the form's `/me` and 2FA status, now and on every change.
    /// TWIN: Android ui/ReauthPasskey.kt `rememberReauthPasskey(me, twoFactorEnabled)`.
    @MainActor func reauthPasskeyUpFront(_ reauth: ReauthPasskeyState, me: Me?, twoFactorEnabled: Bool?) -> some View {
        let upFront = passkeyNeededUpFront(me, twoFactorEnabled: twoFactorEnabled)
        return onAppear { reauth.knownUpFront = upFront }
            .onChange(of: upFront) { _, value in reauth.knownUpFront = value }
    }
}

let SIGN_IN_SETTINGS_CHANGED = "Your sign-in settings changed. Please try again."

/// The leave dialog's re-auth refusal copy, shared by every password-confirmed family action
/// (move-out and person delete). Nil when `error` is not a re-auth refusal.
/// TWIN: Android ui/ReauthPasskey.kt reauthRefusalMessage.
func reauthRefusalMessage(_ error: Error) -> String? {
    if let refusal = error as? ReauthPasskeyRefusal { return refusal.message }
    guard let api = error as? ApiError else { return nil }
    if let factor = reauthFactorMessage(api) { return factor }
    guard api.structuredDetail == nil, let detail = api.detail else { return nil }
    if api.status == 400 && detail.range(of: "password", options: .caseInsensitive) != nil { return "That password didn't match." }
    if api.status == 409 && detail == SIGN_IN_SETTINGS_CHANGED { return detail }
    return nil
}
