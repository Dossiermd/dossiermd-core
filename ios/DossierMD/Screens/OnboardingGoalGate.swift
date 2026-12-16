import SwiftUI

// TWIN: web/src/components/onboarding/GoalGate.tsx ↔ Android ui/OnboardingGoalGate.kt.

let GOAL_GATE_TITLE = "What do you want to use DossierMD for?"
let GOAL_GATE_HINT = "Pick any that fit, or none. We'll suggest a few extra steps to match."

/// The wizard's goal gate: one tickable row per goal on offer. Ticking nothing is allowed.
struct OnboardGoalGate: View {
    let available: [String]
    let selected: [String]
    let enabled: Bool
    let onToggle: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(available, id: \.self) { id in
                if let copy = GOAL_COPY[id] {
                    let on = selected.contains(id)
                    // The row is the toggle (one VoiceOver target); the glyph only draws its state.
                    Button { onToggle(id) } label: {
                        HStack(spacing: 8) {
                            Image(systemName: on ? "checkmark.square.fill" : "square")
                                .foregroundStyle(on ? Color.brandPrimary : Color.brandMutedFg)
                                .accessibilityHidden(true)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(copy.title).font(.body).fontWeight(.semibold).foregroundStyle(.primary)
                                MutedText(copy.blurb)
                            }
                            Spacer(minLength: 0)
                        }
                        .padding(.vertical, 6)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(!enabled)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(on ? [.isButton, .isSelected] : [.isButton])
                    .accessibilityValue(on ? "Selected" : "Not selected")
                }
            }
        }
    }
}
