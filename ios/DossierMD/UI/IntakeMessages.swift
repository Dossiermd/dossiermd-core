import Foundation

// Intake admission copy. THREE-WAY TWIN: web `web/src/lib/intakeMessages.ts` ↔ Android
// `ui/IntakeMessages.kt` ↔ iOS `UI/IntakeMessages.swift` — the same strings and rules, pinned on the
// same vectors by `intakeMessages.test.ts` ↔ `IntakeAdmissionTest.kt` ↔ `IntakeAdmissionTests.swift`.
// The mapper reads ONLY fixed codes and allowlisted validation locations; it never echoes a
// validation `input`/`ctx`, arbitrary server text or a legacy value.

let INTAKE_PENDING_LIMIT_MESSAGE =
    "This questionnaire cannot be submitted yet. Ask the sender to review pending questionnaires, then try again."
let INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE =
    "This saved questionnaire cannot be applied. Review it and add its details manually."
let INTAKE_MAX_USES_INVALID_MESSAGE = "Choose a use limit from 1 to 100."
let INTAKE_CODE_SYSTEM_INVALID_MESSAGE = "Choose a listed code system or leave the item uncoded."
let INTAKE_INVALID_SUBMISSION_MESSAGE = "We couldn't accept these answers. Check the form and try again."
let INTAKE_ALREADY_REVIEWED_MESSAGE = "This questionnaire has already been reviewed. Refresh the list."
let INTAKE_LINK_UNAVAILABLE_MESSAGE =
    "This intake link is unavailable. It may have expired, been revoked or reached its submission limit. Ask the sender for a new link."
let INTAKE_LINK_EXHAUSTED_MESSAGE =
    "This link has reached its submission limit. Create a new link to accept more questionnaires."
let INTAKE_DETAIL_UNAVAILABLE_MESSAGE = "We couldn't load these answers. Try again."

/// The server's `max_uses` bounds (`IntakeLinkCreate`: strict int, 1..100, default 10).
let INTAKE_MAX_USES_DEFAULT = 10
let INTAKE_MAX_USES_MIN = 1
let INTAKE_MAX_USES_MAX = 100

/// The fixed sentence for an intake refusal, or nil when `detail` is not one of the fixed shapes
/// (the caller then falls back to its own generic copy).
func intakeErrorMessage(_ status: Int, _ detail: JSONValue?) -> String? {
    guard let detail else { return nil }
    switch detail {
    case .object(let object):
        let code = object["code"]?.stringValue
        if status == 409 && code == "intake_pending_limit" { return INTAKE_PENDING_LIMIT_MESSAGE }
        if status == 422 && code == "intake_answers_unprocessable" { return INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE }
        return nil
    case .array(let items):
        guard status == 422 else { return nil }
        let fields = items.compactMap { $0.objectValue?["loc"]?.arrayValue?.last?.stringValue }
        if fields.contains("max_uses") { return INTAKE_MAX_USES_INVALID_MESSAGE }
        if fields.contains("code_system") { return INTAKE_CODE_SYSTEM_INVALID_MESSAGE }
        return nil
    case .string(let text):
        if status == 400 && text == "invalid submission" { return INTAKE_INVALID_SUBMISSION_MESSAGE }
        if status == 409 && text == "submission already processed" { return INTAKE_ALREADY_REVIEWED_MESSAGE }
        return nil
    default:
        return nil
    }
}

/// `intakeErrorMessage` for a thrown failure: DossierMD's HTTP answer, read from the error's body.
/// Anything that is not an HTTP answer maps to nil.
func intakeErrorMessage(_ error: Error) -> String? {
    guard let api = error as? ApiError, api.status != 0 else { return nil }
    let root = try? JSONDecoder().decode([String: JSONValue].self, from: Data(api.body.utf8))
    return intakeErrorMessage(api.status, root?["detail"])
}

/// A link with no submissions left (the server then answers its public form 404).
func intakeLinkExhausted(_ useCount: Int, _ maxUses: Int) -> Bool { useCount >= maxUses }

func maxUsesHint(_ n: Int) -> String { "This link can accept up to \(n) \(n == 1 ? "submission" : "submissions")." }

/// Shows a grandfathered limit above 100 as it is.
func usageLine(_ useCount: Int, _ maxUses: Int) -> String { "Used \(useCount) of \(maxUses)" }

/// Shown ONLY while older pages remain — a loaded prefix is never a total.
func loadedCountLabel(_ n: Int) -> String { "Loaded \(n) \(n == 1 ? "questionnaire" : "questionnaires")" }
