package com.dossiermd.ui.onboarding

import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.OnboardDocumentDraft
import com.dossiermd.ui.OnboardDocumentForm

// TWIN: web/src/components/onboarding/MoreDocumentsStep.tsx ↔ iOS Screens/OnboardingSteps*.swift.

/** "1 document uploaded." / "3 documents uploaded." Pinned by MoreDocumentsStepTest. */
internal fun documentsUploadedLine(count: Int): String =
    if (count == 1) "1 document uploaded." else "$count documents uploaded."

/** "Upload more documents": the wizard's own document form (same cap check, Wi-Fi confirm, keyed
 *  retry and password-protected-file copy), looped. The form files each upload in the recap
 *  itself; once one lands this offers "Add another" or "Done". */
@Composable
internal fun MoreDocumentsStep(scope: FollowUpScope) {
    var uploaded by remember { mutableStateOf(0) }
    var adding by remember { mutableStateOf(true) }
    if (adding) {
        // A fresh draft per upload: a chosen file is unsaved input until it is uploaded.
        val draft = remember(uploaded) { OnboardDocumentDraft() }
        SideEffect { scope.markDirty(draft.isDirty) }
        key(uploaded) {
            OnboardDocumentForm(scope.vm, scope.session, scope.selfId, draft, scope.addRecap) {
                uploaded += 1
                adding = false
            }
        }
        return
    }
    SideEffect { scope.markDirty(false) }
    MutedText(documentsUploadedLine(uploaded))
    OutlinedButton(onClick = { adding = true }, modifier = Modifier.fillMaxWidth()) { Text("Add another") }
    Button(onClick = scope.onDone, modifier = Modifier.fillMaxWidth()) { Text("Done") }
}
