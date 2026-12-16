import SwiftUI

// Mirrors web `components/ReadinessCard.tsx`. Presentation ONLY — every number here comes
// from `computeReadiness`/`computeResilience` in UI/Readiness.swift (the twin of
// web/src/lib/readiness.ts ↔ Android ui/Readiness.kt). Never re-derive a score in this file.

/**
 * The daily "how recovered are you" tile — the one thing worth opening the app for on a day
 * when nothing happened.
 *
 * Deliberately NOT a bare number. The score is a button that expands into the contributors
 * that produced it, so "why 72?" is always one tap away and the arithmetic is inspectable.
 * That transparency is the whole differentiator against the closed recovery scores; if the
 * expansion ever gets dropped to save space, the feature has lost its point.
 *
 * Renders NOTHING when there isn't enough signal (`computeReadiness` returns nil) rather
 * than showing an empty gauge or a guessed number — same contract as the score itself. The
 * caller owns the fetches (MeScreen, like every other card there) and simply doesn't render
 * this until they've resolved.
 */
struct ReadinessCard: View {
    /// The person's recent measurement history. `computeReadiness` picks the HRV and
    /// resting-heart-rate series out of it by series key, so ONE list serves both inputs —
    /// no extra per-metric queries.
    let measurements: [MeasurementOut]
    let sleep: [SleepEntryOut]
    /// Today's `readiness_checkin` total (0…`SUBJECTIVE_MAX`), if one was taken.
    var subjective: Double? = nil

    @State private var open = false

    var body: some View {
        let on = today()
        if let readiness = computeReadiness(
            ReadinessInput(
                hrv: measurements,
                restingHr: measurements,
                sleep: sleep,
                subjective: subjective,
                on: on
            )
        ) {
            SectionCard {
                if let note=measurementExclusionNote(measurements) { MutedText(note) }
                header(readiness)
                if open {
                    Divider().overlay(Color.brandBorder).padding(.top, 4)
                    details(readiness, computeResilience(measurements, on))
                }
            }
        } else if let note=measurementExclusionNote(measurements) {
            SectionCard("Readiness") { MutedText("Readiness unavailable"); MutedText(note) }
        }
    }

    // The whole header is the disclosure control — tapping the score IS how you ask "why?".
    @ViewBuilder private func header(_ r: Readiness) -> some View {
        let tone = readinessBandTone(r.band)
        let sensors = r.sensors.joined(separator: ", ")
        Button {
            withAnimation { open.toggle() }
        } label: {
            HStack(spacing: 14) {
                ZStack {
                    // Decorative gauge — the score is spelled out in the button's label below.
                    ZStack {
                        Circle().stroke(Color.brandBorder, lineWidth: 6)
                        Circle()
                            .trim(from: 0, to: CGFloat(min(max(Double(r.score) / 100, 0), 1)))
                            .stroke(toneColor(tone), style: StrokeStyle(lineWidth: 6, lineCap: .round))
                            .rotationEffect(.degrees(-90))
                    }
                    .padding(3)
                    .accessibilityHidden(true)
                    Text("\(r.score)")
                        .font(.system(.title3, design: .serif))
                        .fontWeight(.semibold)
                        .monospacedDigit()
                        .foregroundStyle(toneColor(tone))
                }
                .frame(width: 64, height: 64)

                VStack(alignment: .leading, spacing: 2) {
                    SectionLabel("Readiness today")
                    Text(r.headline)
                        .font(.system(.subheadline, design: .serif))
                        .fontWeight(.semibold)
                        .multilineTextAlignment(.leading)
                        .foregroundStyle(Color.brandForeground)
                    Text("Based on \(sensors) · tap to see why")
                        .font(.caption)
                        .foregroundStyle(Color.brandMutedFg)
                        .multilineTextAlignment(.leading)
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                Image(systemName: open ? "chevron.up" : "chevron.down")
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
                    .accessibilityHidden(true)
            }
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Readiness today, \(r.score) out of 100. \(r.headline). Based on \(sensors).")
        .accessibilityValue(open ? "Expanded" : "Collapsed")
        .accessibilityHint("Shows the signals behind the score")
    }

    @ViewBuilder private func details(_ r: Readiness, _ resilience: Resilience?) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(r.contributors, id: \.key) { c in
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(c.label).font(.footnote).fontWeight(.medium)
                            Text(c.detail).font(.footnote).foregroundStyle(Color.brandMutedFg)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        // Shown whole: the sub-score is a 0-100 reading, and the fractional
                        // tail carries no meaning a reader can act on.
                        Text("\(Int(c.score.rounded()))")
                            .font(.footnote)
                            .fontWeight(.semibold)
                            .monospacedDigit()
                            .foregroundStyle(readinessContributorColor(c.tone))
                    }
                }
            }

            Text(
                "Each signal is scored out of 100 against your own recent normal, then " +
                    "weighted and averaged. Sitting exactly at your baseline scores 70 — " +
                    "that's a normal day, not a warning. Computed on this device."
            )
            .font(.caption)
            .foregroundStyle(Color.brandMutedFg)

            // Distinct from today's score: how STABLE the week has been. Absent below the
            // minimum valid nights, so it simply isn't drawn.
            if let resilience {
                HStack(alignment: .firstTextBaseline, spacing: 4) {
                    Text("This week:")
                        .font(.caption)
                        .fontWeight(.medium)
                    Text(
                        "\(resilience.headline.lowercased()) (HRV varied " +
                            "\(readinessNumText(resilience.cvPercent))% across \(resilience.nights) nights)."
                    )
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
                }
            }
        }
    }
}

// Semantic palette, the same vocabulary the trend pills use: sage = good, ochre = worth
// attention, steel = informational (web BAND_TONE / CONTRIB_TONE).
private func readinessBandTone(_ band: String) -> Tone {
    switch band {
    case "primed", "ready": return .SAGE
    case "take_it_easy": return .OCHRE
    default: return .STEEL
    }
}

private func readinessContributorColor(_ tone: String) -> Color {
    switch tone {
    case "good": return toneColor(.SAGE)
    case "bad": return toneColor(.OCHRE)
    default: return Color.brandMutedFg
    }
}

/// JS number-to-string parity for the inline figures: an integral value prints without a
/// decimal point ("6"), everything else keeps its decimals ("6.3").
private func readinessNumText(_ v: Double) -> String {
    v.truncatingRemainder(dividingBy: 1.0) == 0.0 ? String(Int(v)) : String(v)
}
