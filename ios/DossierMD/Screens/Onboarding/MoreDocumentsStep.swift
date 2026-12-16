import SwiftUI

// TWIN: web/src/components/onboarding/MoreDocumentsStep.tsx ↔ Android ui/onboarding/MoreDocumentsStep.kt.

/// "1 document uploaded." / "3 documents uploaded." Pinned by OnboardingStepsBTests.
func documentsUploadedLine(_ count: Int) -> String {
    count == 1 ? "1 document uploaded." : "\(count) documents uploaded."
}

/// "Upload more documents": the wizard's own document form (same cap check, Wi-Fi confirm, keyed
/// retry and password-protected-file copy), looped. The form files each upload in the recap
/// itself; once one lands this offers "Add another" or "Done".
struct MoreDocumentsStep: View {
    let scope: FollowUpScope

    @State private var uploaded = 0
    @State private var adding = true

    var body: some View {
        if adding {
            // A fresh form (and draft) per upload: a chosen file is unsaved input until it is uploaded.
            OnboardMoreDocumentForm(
                vm: scope.vm, session: scope.session, memberId: scope.selfId,
                onRecap: scope.addRecap, onDirty: scope.markDirty
            ) {
                uploaded += 1
                adding = false
                scope.markDirty(false)
            }
            .id(uploaded)
        } else {
            MutedText(documentsUploadedLine(uploaded))
                .onAppear { scope.markDirty(false) }
            Button { adding = true } label: {
                Text("Add another").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            Button { scope.onDone() } label: {
                Text("Done").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
        }
    }
}
