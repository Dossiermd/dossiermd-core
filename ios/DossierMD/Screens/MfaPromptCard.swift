import SwiftUI

// TWIN: web components/home/MfaPromptCard.tsx ↔ Android ui/MfaPromptCard.kt.
/// Byte-identical with web/Android `ONBOARDING_KEYS`.
let MFA_PROMPT_ONBOARDING_KEY = "mfa_prompt"
let MFA_PROMPT_TITLE = "Protect your health records"
let MFA_PROMPT_BODY = "Add a passkey or authenticator app so a stolen password isn't enough."

/// `mfa_enrolled` strictly false: an older server or an old snapshot shows nothing. The Security
/// screen is open to every role, so only the demo hides it.
func showsMfaPrompt(_ me: Me) -> Bool {
    !me.is_demo && me.mfa_enrolled == false && me.onboarding[MFA_PROMPT_ONBOARDING_KEY] == nil
}

struct MfaPromptCard: View {
    let me: Me
    let onSetUp: () -> Void
    let onNotNow: () -> Void
    // Best-effort like every onboarding mark: "Not now" holds on screen even if the save failed.
    @State private var dismissed = false

    var body: some View {
        if !dismissed, showsMfaPrompt(me) {
            SectionCard(MFA_PROMPT_TITLE) {
                MutedText(MFA_PROMPT_BODY)
                HStack(spacing: 8) {
                    Button("Set up", action: onSetUp).buttonStyle(.borderedProminent)
                    Button("Not now") { dismissed = true; onNotNow() }
                }
            }
        }
    }
}
