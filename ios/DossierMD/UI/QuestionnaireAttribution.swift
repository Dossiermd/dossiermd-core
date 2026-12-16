import SwiftUI

/// Twin: web QuestionnaireAttribution.tsx ↔ Android ui/QuestionnaireAttribution.kt.
struct QuestionnaireAttribution: View {
    let attribution: String?

    var body: some View {
        if let attribution, !attribution.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            MutedText("Source: \(attribution)")
                .accessibilityIdentifier("questionnaire-source")
        }
    }
}
