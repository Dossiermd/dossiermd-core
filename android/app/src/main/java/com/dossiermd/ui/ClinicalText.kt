package com.dossiermd.ui

import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics

// New clinical free text is at most 16 KiB of UTF-8 per field. A field over it is
// refused HERE, with the server's own sentence, before anything is sent — the draft stays.
// TWIN: web `web/src/lib/clinicalText.ts` ↔ iOS `UI/ClinicalText.swift` ↔ server
// `app/services/clinical_text.py` (`CLINICAL_TEXT_MAX_BYTES` / `CLINICAL_TEXT_MESSAGE`).

const val CLINICAL_TEXT_MAX_BYTES = 16_384
const val CLINICAL_TEXT_MESSAGE = "This field is too long. Use 16 KiB or less."

/** True when [value] is more than [CLINICAL_TEXT_MAX_BYTES] bytes of UTF-8 (null is never too large). */
fun clinicalTextTooLarge(value: String?): Boolean =
    value != null && value.toByteArray(Charsets.UTF_8).size > CLINICAL_TEXT_MAX_BYTES

/** The inline field error for [value], or null. */
fun clinicalTextError(value: String?): String? = if (clinicalTextTooLarge(value)) CLINICAL_TEXT_MESSAGE else null

/** Every free-text field of a manual immunisation dose — the submission boundary checks all four,
 *  whether or not the form shows the field. */
fun immunizationTextTooLarge(body: com.dossiermd.data.ImmunizationCreate): Boolean =
    listOf(body.lot, body.provider, body.site, body.notes).any(::clinicalTextTooLarge)

/** The inline error under a clinical free-text field: nothing while [value] fits. */
@androidx.compose.runtime.Composable
fun ClinicalTextError(value: String?) {
    val message = clinicalTextError(value) ?: return
    androidx.compose.material3.Text(
        message,
        color = androidx.compose.material3.MaterialTheme.colorScheme.error,
        style = androidx.compose.material3.MaterialTheme.typography.bodySmall,
        modifier = androidx.compose.ui.Modifier.semantics { liveRegion = LiveRegionMode.Polite },
    )
}
