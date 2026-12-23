import SwiftUI

// TWIN: web components/home/RecoveryPhrasePromptCard.tsx ↔ Android ui/RecoveryPhrasePromptCard.kt.
let RECOVERY_PROMPT_TITLE = "Make a new recovery phrase"
let RECOVERY_PROMPT_BODY =
    "This family has no recovery phrase you can use. If you forget your password and have no other signed-in device, you could lose its records."
let RECOVERY_PROMPT_ACTION = "Make a phrase"

func showsRecoveryPhrasePrompt(_ session: Session) -> Bool {
    session.me.recovery_phrase_needed.contains(session.activeFamilyId)
}

/// For an owner of a family whose phrase nobody holds. No "Not now": the server drops the family
/// from the list as soon as an owner makes a phrase.
struct RecoveryPhrasePromptCard: View {
    let session: Session
    let onOpenSecurity: () -> Void

    var body: some View {
        if showsRecoveryPhrasePrompt(session) {
            SectionCard(RECOVERY_PROMPT_TITLE) {
                MutedText(RECOVERY_PROMPT_BODY)
                Button(RECOVERY_PROMPT_ACTION, action: onOpenSecurity).buttonStyle(.borderedProminent)
            }
        }
    }
}
