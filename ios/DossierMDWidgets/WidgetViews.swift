import SwiftUI
import WidgetKit

// The shared presentation pieces every DossierMD widget composes from — the iOS half of the
// design's widget gallery. Port of the composables in android `app/…/widget/DossierMDWidget.kt`;
// keep the two visually in step.
//
// Two differences from Android are structural, not stylistic:
//
//  * SwiftUI can draw. `Canvas`/`Path` work inside a widget, so rings and sparklines are real
//    vector shapes here rather than the bitmaps Glance forces.
//  * WidgetKit gives us the **accessory families** — `.accessoryCircular`, `.accessoryRectangular`,
//    `.accessoryInline`. Those are the lock-screen and watchOS complication slots, so on iOS the
//    design's watch section and lock-screen section are served by the SAME widget definitions
//    rather than a separate module.

// MARK: - Tones

/// Resolve a snapshot tone KEY onto the app's existing `Tone` set, so the widgets and the app draw
/// from ONE palette definition (UI/Theme.swift) rather than a widget copy that drifts. An unknown
/// key falls back to muted rather than trapping — a snapshot written by a newer build must never
/// crash an older widget. Twin: Kotlin `WidgetPalette.tone`.
func widgetTone(_ key: String) -> Tone {
    switch key {
    case "sage": return .SAGE
    case "ochre": return .OCHRE
    case "clay": return .CLAY
    case "plum": return .PLUM
    case "steel": return .STEEL
    case "primary", "teal": return .TEAL
    default: return .MUTED
    }
}

func toneColor(key: String) -> Color { toneColor(widgetTone(key)) }
func toneTint(key: String) -> Color { toneTint(widgetTone(key)) }

// MARK: - Primitives

/// The 10 pt letterspaced caption above every block.
struct Caption: View {
    let text: String
    var body: some View {
        Text(text.uppercased())
            .font(.system(size: 10, weight: .bold))
            .kerning(1.2)
            .foregroundStyle(Color.brandMutedFg)
            .lineLimit(1)
    }
}

/// A big figure. `monospacedDigit` is the iOS equivalent of the design's tabular numerals — it
/// stops a ticking value from jittering its own layout.
struct Figure: View {
    let text: String
    var size: CGFloat = 28
    var color: Color = .brandForeground
    var body: some View {
        Text(text)
            .font(.system(size: size, weight: .bold))
            .monospacedDigit()
            .foregroundStyle(color)
            .lineLimit(1)
            .minimumScaleFactor(0.7)
    }
}

/// A progress ring with content in the middle. Real vector arcs, unlike the Glance twin.
struct RingStat<Content: View>: View {
    let fraction: Double
    let ink: Color
    var diameter: CGFloat = 72
    var track: Color = .brandMuted
    @ViewBuilder var content: () -> Content

    var body: some View {
        ZStack {
            Circle()
                .stroke(track, style: StrokeStyle(lineWidth: diameter * 0.11))
            Circle()
                .trim(from: 0, to: ringFraction(fraction, 1))
                .stroke(ink, style: StrokeStyle(lineWidth: diameter * 0.11, lineCap: .round))
                .rotationEffect(.degrees(-90))
            content()
        }
        .frame(width: diameter, height: diameter)
    }
}

/// A sparkline with its reference band shaded behind it.
///
/// The band is the point: a fortnight of blood-pressure readings means nothing without the normal
/// range drawn behind them, and `sparkSpan` guarantees it is inside the visible window even when
/// every reading sits above it.
struct Sparkline: View {
    let vital: VitalSnap
    var height: CGFloat = 30

    var body: some View {
        Canvas { context, size in
            guard !vital.series.isEmpty else { return }
            let pad = 2.0
            let span = sparkSpan(vital.series, bandLow: vital.bandLow, bandHigh: vital.bandHigh)

            if let band = sparkBandRect(
                bandLow: vital.bandLow, bandHigh: vital.bandHigh,
                h: size.height, pad: pad, span: span
            ) {
                let rect = CGRect(
                    x: 0, y: band.top, width: size.width, height: Swift.max(1, band.bottom - band.top)
                )
                context.fill(Path(rect), with: .color(toneTint(key: vital.tone)))
            }

            let pts = sparkPoints(
                vital.series, w: size.width, h: size.height, pad: pad, span: span
            )
            var path = Path()
            for (i, p) in pts.enumerated() {
                if i == 0 { path.move(to: p) } else { path.addLine(to: p) }
            }
            context.stroke(
                path,
                with: .color(toneColor(key: vital.tone)),
                style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round)
            )
            // The newest reading gets a dot: on a strip this small the right-hand end is the only
            // part anyone actually reads, so it earns the emphasis.
            if let last = pts.last {
                let r = 2.8
                let dot = CGRect(x: last.x - r, y: last.y - r, width: r * 2, height: r * 2)
                context.fill(Path(ellipseIn: dot), with: .color(toneColor(key: vital.tone)))
            }
        }
        .frame(height: height)
        // A Canvas is invisible to VoiceOver without this — the text alternative charts are
        // required to carry (CLAUDE.md accessibility rules).
        .accessibilityElement()
        .accessibilityLabel(
            "\(vital.label) trend, \(vital.series.count) readings, latest \(vital.value) \(vital.unit)"
                + (vital.status.isEmpty ? "" : ", \(vital.status.lowercased())")
        )
    }
}

/// A time · rail · title · status row — the agenda line, shared by every list surface.
struct AgendaRow: View {
    let item: WidgetItem
    var showTime = true

    var body: some View {
        HStack(spacing: 9) {
            if showTime, !item.time.isEmpty {
                Text(item.time)
                    .font(.system(size: 13, weight: .bold))
                    .monospacedDigit()
                    .foregroundStyle(Color.brandForeground)
                    .frame(width: 44, alignment: .leading)
            }
            RoundedRectangle(cornerRadius: 2)
                .fill(toneColor(key: item.tone.isEmpty ? "primary" : item.tone))
                .frame(width: 3, height: 24)
            VStack(alignment: .leading, spacing: 1) {
                Text(item.title.isEmpty ? "(untitled)" : item.title)
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(Color.brandForeground)
                    .lineLimit(1)
                if !item.sub.isEmpty {
                    Text(item.sub)
                        .font(.system(size: 11))
                        .foregroundStyle(Color.brandMutedFg)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 0)
            if !item.mark.isEmpty {
                Text(item.mark)
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(item.done ? toneColor(.SAGE) : Color.brandMutedFg)
            }
        }
    }
}

/// The "nothing to show" state — a widget must always say something.
struct EmptyBody: View {
    let title: String
    let message: String
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Caption(text: title)
            Text(message)
                .font(.system(size: 12))
                .foregroundStyle(Color.brandMutedFg)
            Spacer(minLength: 0)
        }
    }
}
