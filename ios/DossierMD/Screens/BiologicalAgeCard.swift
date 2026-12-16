import SwiftUI

// Mirrors web `components/BiologicalAgeCard.tsx`. The formula is server-side
// (app/services/phenoage.py) — there is no client twin to drift, only presentation.

/// Under this many years, the gap is noise rather than a finding worth colouring.
private let MEANINGFUL_DELTA_YEARS = 1.0

/**
 * Biological age from bloodwork (Levine 2018 PhenoAge).
 *
 * This is the one figure here that could most easily become health-anxiety bait, so the copy
 * is deliberately careful: it is presented as a **population mortality-risk model**, the nine
 * inputs and their individual effects are always one tap away, the paper is cited, and the
 * card says in plain words that it is not a diagnosis. A number this evocative has to show
 * its working — never render the bare figure.
 *
 * Renders nothing when the endpoint 404s, which it does whenever any of the nine markers is
 * missing or stale. Absence is the correct output of an honest model, not an error state —
 * so there is no error row and no retry: the failure simply leaves `.value` nil.
 */
struct BiologicalAgeCard: View {
    let repo: DossierMDRepository
    let session: Session
    let memberId: String
    let currentSession: () -> Session?

    @State private var open = false
    @State private var result: LoadState<PhenoAgeOut> = .loading

    var body: some View {
        // The zero-height anchor keeps the load task alive while the card renders nothing
        // (GeneticsPersonSection idiom) — which is the case for every person until the
        // request resolves, and permanently for anyone without the full marker panel.
        ZStack(alignment: .leading) {
            Color.clear.frame(height: 0)
            if session.permitsRead(["labs"]), let d = result.value { card(d) }
            // Too much lab history to estimate is an answer — said, never the 404's silence.
            if session.permitsRead(["labs"]), let budget = readBudgetRefusal(result.error) {
                SectionCard("Biological age") { MutedText(budget) }
            }
        }
        .loadTask(id: "\(memberId)|bioage", session: session, flags: ["labs"], currentSession: currentSession, into: $result) {
            try await repo.api.biologicalAge(session.activeFamilyId, memberId)
        }
    }

    @ViewBuilder private func card(_ d: PhenoAgeOut) -> some View {
        SectionCard(
            "Biological age",
            action: {
                Button(open ? "Hide" : "How?") { withAnimation { open.toggle() } }
                    .accessibilityLabel(
                        open ? "Hide how this estimate was calculated"
                             : "How was this estimate calculated?"
                    )
            }
        ) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("\(Int(roundHalfUp(d.phenotypic_age)))")
                    .font(.system(.largeTitle, design: .serif))
                    .fontWeight(.semibold)
                    .monospacedDigit()
                Text("vs \(Int(roundHalfUp(d.chronological_age))) actual")
                    .font(.footnote)
                    .foregroundStyle(Color.brandMutedFg)
            }
            Text(deltaPhrase(d.age_delta))
                .font(.subheadline)
                .fontWeight(.medium)
                .foregroundStyle(deltaColor(d.age_delta))

            if open { explainer(d) }
        }
    }

    @ViewBuilder private func explainer(_ d: PhenoAgeOut) -> some View {
        Divider().overlay(Color.brandBorder).padding(.top, 4)

        Text(
            "Estimated from nine routine blood markers plus your age, using the PhenoAge " +
                "model (Levine et al., Aging, 2018, derived on NHANES III). It summarises " +
                "population-level mortality risk associated with these markers."
        )
        .font(.caption)
        .foregroundStyle(Color.brandMutedFg)

        // The shared disclaimer, so the "not a diagnosis" wording + a11y match every other
        // interpretive surface. This line is not optional on this card.
        MedicalDisclaimer(
            "This is not a diagnosis and not a measure of how long you will live. Discuss " +
                "anything that concerns you with a clinician."
        )

        SectionLabel("What moved it")
            .padding(.top, 4)

        VStack(alignment: .leading, spacing: 6) {
            // Biggest movers first — that's the order a reader wants to audit the number in.
            ForEach(d.contributors.sorted { abs($0.effect_years) > abs($1.effect_years) }, id: \.key) { c in
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(c.label).font(.footnote).fontWeight(.medium)
                        Text("\(numText(c.value)) \(c.unit)")
                            .font(.footnote)
                            .foregroundStyle(Color.brandMutedFg)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Text(effectText(c.effect_years))
                        .font(.footnote)
                        .monospacedDigit()
                        .foregroundStyle(directionColor(c.direction))
                }
            }
        }

        Text(
            "Each figure is that marker's own effect, measured by swapping it alone for a " +
                "healthy reference value. The model is non-linear, so they don't add up to " +
                "the total."
        )
        .font(.caption2)
        .foregroundStyle(Color.brandMutedFg)
    }
}

// MARK: - Presentation helpers (twins of the web card's local helpers)

private func deltaColor(_ delta: Double) -> Color {
    if abs(delta) < MEANINGFUL_DELTA_YEARS { return toneColor(.STEEL) }
    return toneColor(delta < 0 ? .SAGE : .OCHRE)
}

private func deltaPhrase(_ delta: Double) -> String {
    let years = abs(delta)
    if years < MEANINGFUL_DELTA_YEARS { return "about the same as your actual age" }
    let rounded = years >= 10 ? roundHalfUp(years) : roundHalfUp(years * 10) / 10
    let noun = rounded == 1 ? "year" : "years"
    return "\(numText(rounded)) \(noun) \(delta < 0 ? "younger" : "older") than your actual age"
}

private func directionColor(_ direction: String) -> Color {
    switch direction {
    case "older": return toneColor(.OCHRE)
    case "younger": return toneColor(.SAGE)
    default: return Color.brandMutedFg
    }
}

/// Signed contribution, e.g. "+1.4y" / "-0.6y". The sign is taken from the RAW value (as on
/// web), so a marker that rounds to zero still reads as the direction it actually pushed.
private func effectText(_ years: Double) -> String {
    "\(years > 0 ? "+" : "")\(numText(roundHalfUp(years * 10) / 10))y"
}

/// JS `Math.round` parity (half-up), so the figures match the web card exactly.
private func roundHalfUp(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

/// JS number-to-string parity: an integral value prints without a decimal point.
private func numText(_ v: Double) -> String {
    v.truncatingRemainder(dividingBy: 1.0) == 0.0 ? String(Int(v)) : String(v)
}
