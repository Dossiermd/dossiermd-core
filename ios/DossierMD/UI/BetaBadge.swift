import SwiftUI

// Twins: web components/BetaBadge.tsx ↔ Android ui/BetaBadge.kt.
// Reuses Pill's capsule with foreground text on its tone tint (AA contrast).
struct BetaBadge: View {
    var body: some View {
        Pill(text: "Beta", tone: .OCHRE, foreground: Color.brandForeground)
            .accessibilityLabel("Beta")
    }
}
