import SwiftUI

// New clinical free text is at most 16 KiB of UTF-8 per field. A field over it is
// refused HERE, with the server's own sentence, before anything is sent — the draft stays.
// TWIN: web `web/src/lib/clinicalText.ts` ↔ Android `ui/ClinicalText.kt` ↔ server
// `app/services/clinical_text.py` (`CLINICAL_TEXT_MAX_BYTES` / `CLINICAL_TEXT_MESSAGE`).

let CLINICAL_TEXT_MAX_BYTES = 16_384
let CLINICAL_TEXT_MESSAGE = "This field is too long. Use 16 KiB or less."

/// True when `value` is more than `CLINICAL_TEXT_MAX_BYTES` bytes of UTF-8 (nil is never too large).
func clinicalTextTooLarge(_ value: String?) -> Bool {
    guard let value else { return false }
    return value.utf8.count > CLINICAL_TEXT_MAX_BYTES
}

/// The inline field error for `value`, or nil.
func clinicalTextError(_ value: String?) -> String? { clinicalTextTooLarge(value) ? CLINICAL_TEXT_MESSAGE : nil }

/// Every free-text field of a manual immunisation dose — the submission boundary checks all four,
/// whether or not the form shows the field.
func immunizationTextTooLarge(_ body: ImmunizationCreate) -> Bool {
    [body.lot, body.provider, body.site, body.notes].contains(where: clinicalTextTooLarge)
}

/// The inline error under a clinical free-text field: nothing while `value` fits.
struct ClinicalTextError: View {
    let value: String?

    var body: some View {
        if let message = clinicalTextError(value) { WriteErrorText(message: message) }
    }
}
