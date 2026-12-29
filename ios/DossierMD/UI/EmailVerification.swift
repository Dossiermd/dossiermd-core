import Foundation

// TWIN: web/src/lib/emailVerification.ts ↔ android ui/EmailVerification.kt ↔ server
// app/services/email_verification.py normalize_code. Vectors pinned in TwinLogicTests.swift.
let CODE_LENGTH = 6
let CODE_INVALID_COPY = "That code is wrong or has expired."
let RESEND_COPY = "Didn't get it? Resend"
let VERIFIED_COPY = "Verified"
let UNVERIFIED_COPY = "Unverified"
let PENDING_COPY = "Waiting for confirmation"
let CANCEL_CHANGE_COPY = "Cancel change"
let CHANGE_CANCELLED_COPY = "Email change cancelled."
let CANCEL_CHANGE_FAILED_COPY = "Couldn't cancel the change. Try again."
func codeSentCopy(_ email: String) -> String { "We sent a 6-digit code to \(email)." }
func changeCodeSentCopy(_ email: String) -> String {
    "If this address can be used, we sent a 6-digit code to \(email)."
}

// Keep ONLY ASCII digits: digit ranges agree across languages; whitespace does not.
func normalizeCode(_ s: String) -> String {
    String(String.UnicodeScalarView(s.unicodeScalars.filter { ("0"..."9").contains($0) }))
}

func isCompleteCode(_ s: String) -> Bool { normalizeCode(s).count == CODE_LENGTH }

func emailBadge(_ status: String) -> String? {
    switch status {
    case "verified": return VERIFIED_COPY
    case "unverified": return UNVERIFIED_COPY
    default: return nil
    }
}

func canVerify(_ status: String) -> Bool { status == "unverified" }

func isVerificationSent(_ x: Any?) -> Bool {
    (x as? [String: Any])?["status"] as? String == "verification_sent"
}

func codeErrorMessage(_ err: Error) -> String? {
    guard let http = err as? ApiError, http.status == 400 else { return nil }
    let detail = (try? JSONSerialization.jsonObject(with: Data(http.body.utf8)) as? [String: Any])?["detail"] as? [String: Any]
    guard let code = detail?["code"] as? String, code != "code_invalid" else { return CODE_INVALID_COPY }
    return detail?["message"] as? String
}
